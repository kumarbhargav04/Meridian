//! Chromium (Chrome / Edge) implementation of [`BrowserEngine`] driven over the
//! Chrome DevTools Protocol on loopback.
//!
//! Every launch uses a throw-away profile directory so Meridian never touches the
//! user's real browser profile, cookies or history.
//!
//! ## Stealth Compatibility Mode
//! The optional mode is deliberately limited to *compatibility* adjustments:
//! a regular desktop User-Agent (Chromium's headless build advertises
//! "HeadlessChrome") and a fixed desktop viewport. It never hides
//! `navigator.webdriver`, never patches fingerprints, and is never used to defeat
//! CAPTCHAs, bot detection, rate limits or access controls.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::process::{Command as StdCommand, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, OnceLock};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use base64::Engine as _;
use serde_json::{json, Value};
use tokio::process::{Child, Command};
use tokio::sync::broadcast;
use tokio::time::sleep;

use crate::cdp::{CdpConnection, CdpEvent};
use crate::engine::{
    unique_id, ActionResult, BrowserAction, BrowserEngine, DomResult, EngineCapabilities,
    FormField, NavigationResult, PageInfo, ScrollDirection, WaitState, WaitUntil,
};
use crate::url_policy::validate_navigation_url;
use crate::{EngineError, EngineKind, LaunchConfig};

/// Fixed desktop viewport used for every page.
pub const VIEWPORT_WIDTH: u32 = 1440;
pub const VIEWPORT_HEIGHT: u32 = 900;

const LAUNCH_TIMEOUT: Duration = Duration::from_secs(25);
const DEFAULT_NAVIGATION_TIMEOUT_MS: u64 = 30_000;
const POLL_INTERVAL: Duration = Duration::from_millis(100);

/// Default upper bound on simultaneously open pages per browser session.
pub const DEFAULT_MAX_PAGES_PER_SESSION: usize = 4;

/// Non-essential asset URL patterns blocked in read-only mode. HTML, CSS and
/// JavaScript stay enabled so pages still render and interact normally.
pub const BLOCKED_ASSET_PATTERNS: [&str; 21] = [
    "*.png*", "*.jpg*", "*.jpeg*", "*.gif*", "*.webp*", "*.svg*", "*.ico*", "*.bmp*", "*.avif*",
    "*.woff*", "*.woff2*", "*.ttf*", "*.otf*", "*.eot*", "*.mp4*", "*.webm*", "*.mp3*", "*.wav*",
    "*.ogg*", "*.m4a*", "*.mov*",
];

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

struct PageHandle {
    target_id: String,
    session_id: String,
    created_seq: u64,
    last_activity_ms: AtomicU64,
}

/// Pick the least-recently-active page (oldest activity timestamp, then oldest creation
/// order) to evict when a session exceeds its page bound.
fn lru_page_victim(pages: &HashMap<String, PageHandle>) -> Option<String> {
    pages
        .iter()
        .min_by_key(|(_, handle)| {
            (
                handle.last_activity_ms.load(Ordering::Relaxed),
                handle.created_seq,
            )
        })
        .map(|(page_id, _)| page_id.clone())
}

/// Locate an installed Chromium-based browser.
///
/// Order: explicit env override (`MERIDIAN_CHROMIUM_PATH`, then `CHROME_PATH`),
/// then well-known install locations for Chrome, Edge and Chromium.
pub fn find_browser_path() -> Option<PathBuf> {
    for key in ["MERIDIAN_CHROMIUM_PATH", "CHROME_PATH"] {
        if let Ok(value) = std::env::var(key) {
            let path = PathBuf::from(value.trim());
            if path.is_file() {
                return Some(path);
            }
        }
    }

    let mut candidates: Vec<PathBuf> = Vec::new();
    #[cfg(target_os = "windows")]
    {
        let roots = [
            std::env::var("PROGRAMFILES").ok(),
            std::env::var("PROGRAMFILES(X86)").ok(),
            std::env::var("LOCALAPPDATA").ok(),
        ];
        for root in roots.into_iter().flatten() {
            let root = PathBuf::from(root);
            candidates.push(root.join("Google/Chrome/Application/chrome.exe"));
            candidates.push(root.join("Microsoft/Edge/Application/msedge.exe"));
            candidates.push(root.join("Chromium/Application/chrome.exe"));
        }
    }
    #[cfg(target_os = "macos")]
    {
        candidates.push(PathBuf::from(
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ));
        candidates.push(PathBuf::from(
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ));
        candidates.push(PathBuf::from(
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ));
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        for binary in [
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
            "microsoft-edge",
        ] {
            if let Some(found) = which(binary) {
                candidates.push(found);
            }
        }
    }

    candidates.into_iter().find(|p| p.is_file())
}

#[cfg(all(unix, not(target_os = "macos")))]
fn which(binary: &str) -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    std::env::split_paths(&path_var)
        .map(|dir| dir.join(binary))
        .find(|p| p.is_file())
}

/// Build the regular desktop User-Agent used by Stealth Compatibility Mode.
///
/// Takes a CDP `Browser.getVersion` product string such as
/// `HeadlessChrome/159.0.0.0` or `Chrome/159.0.0.0` and returns a normal desktop
/// UA. Returns `None` when no version can be extracted.
pub fn desktop_user_agent(product: &str) -> Option<String> {
    let version = product
        .split('/')
        .nth(1)
        .map(str::trim)
        .filter(|v| !v.is_empty() && v.chars().all(|c| c.is_ascii_digit() || c == '.'))?;
    Some(format!(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{version} Safari/537.36"
    ))
}

fn read_devtools_port(path: &Path) -> Option<(u16, String)> {
    let content = std::fs::read_to_string(path).ok()?;
    let mut lines = content.lines();
    let port: u16 = lines.next()?.trim().parse().ok()?;
    let ws_path = lines.next()?.trim().to_string();
    if port == 0 || !ws_path.starts_with('/') {
        return None;
    }
    Some((port, ws_path))
}

/// Chromium engine backed by a locally spawned browser process.
pub struct ChromiumCdpEngine {
    allow_private_hosts: bool,
    config: Option<LaunchConfig>,
    child: Option<Child>,
    profile_dir: Option<PathBuf>,
    cdp: Option<Arc<CdpConnection>>,
    browser_path: Option<PathBuf>,
    browser_version: Option<String>,
    pages: HashMap<String, PageHandle>,
    page_counter: u64,
    max_pages: usize,
}

impl ChromiumCdpEngine {
    pub fn new(allow_private_hosts: bool) -> Self {
        Self {
            allow_private_hosts,
            config: None,
            child: None,
            profile_dir: None,
            cdp: None,
            browser_path: None,
            browser_version: None,
            pages: HashMap::new(),
            page_counter: 0,
            max_pages: DEFAULT_MAX_PAGES_PER_SESSION,
        }
    }

    /// Bound the number of simultaneously open pages (oldest pages are closed first).
    pub fn with_max_pages(mut self, max_pages: usize) -> Self {
        self.max_pages = max_pages.max(1);
        self
    }

    fn cdp(&self) -> Result<Arc<CdpConnection>, EngineError> {
        self.cdp
            .clone()
            .ok_or_else(|| EngineError::Browser("browser is not launched".into()))
    }

    fn page(&self, page_id: &str) -> Result<&PageHandle, EngineError> {
        let handle = self
            .pages
            .get(page_id)
            .ok_or_else(|| EngineError::Browser(format!("unknown page '{page_id}'")))?;
        handle.last_activity_ms.store(now_ms(), Ordering::Relaxed);
        Ok(handle)
    }

    async fn close_target_id(&self, target_id: &str) {
        if let Ok(cdp) = self.cdp() {
            let _ = cdp
                .send("Target.closeTarget", json!({ "targetId": target_id }), None)
                .await;
        }
    }

    /// Close least-recently-active pages until the session is within its page limit.
    /// The newly created page (highest activity timestamp) is naturally protected.
    async fn evict_lru_pages(&mut self) {
        while self.pages.len() > self.max_pages {
            let victim = lru_page_victim(&self.pages);
            match victim.and_then(|page_id| self.pages.remove(&page_id)) {
                Some(handle) => self.close_target_id(&handle.target_id).await,
                None => break,
            }
        }
    }

    async fn eval_value(&self, session_id: &str, expression: &str) -> Result<Value, EngineError> {
        let cdp = self.cdp()?;
        let response = cdp
            .send(
                "Runtime.evaluate",
                json!({
                    "expression": expression,
                    "returnByValue": true,
                    "awaitPromise": true,
                }),
                Some(session_id),
            )
            .await?;
        if let Some(exception) = response.get("exceptionDetails") {
            let message = exception
                .pointer("/exception/description")
                .and_then(Value::as_str)
                .or_else(|| exception.get("text").and_then(Value::as_str))
                .unwrap_or("page script threw an exception");
            let first_line = message.lines().next().unwrap_or(message);
            return Err(EngineError::Browser(format!(
                "page script error: {first_line}"
            )));
        }
        Ok(response
            .pointer("/result/value")
            .cloned()
            .unwrap_or(Value::Null))
    }

    async fn wait_until_ready(
        &self,
        page_id: &str,
        wait_until: WaitUntil,
        timeout_ms: u64,
    ) -> Result<(), EngineError> {
        let handle = self.page(page_id)?;
        let started = Instant::now();
        let deadline = started + Duration::from_millis(timeout_ms);
        loop {
            let state = self
                .eval_value(&handle.session_id, "document.readyState")
                .await
                .ok()
                .and_then(|v| v.as_str().map(str::to_string))
                .unwrap_or_default();
            let reached = match wait_until {
                WaitUntil::DomContentLoaded => state == "interactive" || state == "complete",
                WaitUntil::Load | WaitUntil::NetworkIdle => state == "complete",
            };
            if reached {
                break;
            }
            if Instant::now() >= deadline {
                return Err(EngineError::Timeout(format!(
                    "page did not reach {wait_until:?} within {timeout_ms}ms (readyState={state})"
                )));
            }
            sleep(POLL_INTERVAL).await;
        }

        if wait_until == WaitUntil::NetworkIdle {
            // Approximate network-idle: loaded resource count must stay unchanged for 600 ms
            // (bounded to 6 extra seconds so long-polling pages do not stall forever).
            let quiet_deadline = Instant::now() + Duration::from_secs(6);
            let mut last_count = self.resource_count(&handle.session_id).await;
            let mut stable_since = Instant::now();
            loop {
                sleep(POLL_INTERVAL).await;
                let count = self.resource_count(&handle.session_id).await;
                if count != last_count {
                    last_count = count;
                    stable_since = Instant::now();
                } else if stable_since.elapsed() >= Duration::from_millis(600)
                    || Instant::now() >= quiet_deadline
                {
                    break;
                }
            }
        }
        Ok(())
    }

    async fn resource_count(&self, session_id: &str) -> u64 {
        self.eval_value(
            session_id,
            "performance.getEntriesByType('resource').length",
        )
        .await
        .ok()
        .and_then(|v| v.as_u64())
        .unwrap_or(0)
    }

    async fn js_click(&self, session_id: &str, selector: &str) -> Result<Value, EngineError> {
        let sel = js_string(selector);
        let script = format!(
            "(() => {{\n\
             const sel = {sel};\n\
             let el;\n\
             try {{ el = document.querySelector(sel); }} catch (e) {{ return {{ok:false, code:'invalid_selector', message:'invalid CSS selector'}}; }}\n\
             if (!el) return {{ok:false, code:'element_not_found', message:'no element matches selector'}};\n\
             if (el.disabled === true || el.getAttribute('aria-disabled') === 'true') return {{ok:false, code:'action_failed', message:'element is disabled'}};\n\
             el.scrollIntoView({{block:'center', inline:'center'}});\n\
             try {{ el.focus({{preventScroll:true}}); }} catch (e) {{}}\n\
             el.click();\n\
             return {{ok:true, tag:String(el.tagName||'').toLowerCase()}};\n\
             }})()"
        );
        let value = self.eval_value(session_id, &script).await?;
        unpack_action_value(value)
    }

    async fn js_type(
        &self,
        session_id: &str,
        selector: &str,
        text: &str,
        clear: bool,
    ) -> Result<Value, EngineError> {
        let sel = js_string(selector);
        let text = js_string(text);
        let clear = if clear { "true" } else { "false" };
        let script = format!(
            "(() => {{\n\
             const sel = {sel}; const text = {text}; const clear = {clear};\n\
             let el;\n\
             try {{ el = document.querySelector(sel); }} catch (e) {{ return {{ok:false, code:'invalid_selector', message:'invalid CSS selector'}}; }}\n\
             if (!el) return {{ok:false, code:'element_not_found', message:'no element matches selector'}};\n\
             const tag = String(el.tagName||'').toLowerCase();\n\
             if (tag === 'select') return {{ok:false, code:'action_failed', message:'use the select action for select elements'}};\n\
             const editable = (tag === 'input' || tag === 'textarea') ? !el.disabled && !el.readOnly : !!el.isContentEditable;\n\
             if (!editable) return {{ok:false, code:'action_failed', message:'element is not an editable text field'}};\n\
             if (el.disabled === true) return {{ok:false, code:'action_failed', message:'element is disabled'}};\n\
             el.scrollIntoView({{block:'center', inline:'center'}});\n\
             try {{ el.focus({{preventScroll:true}}); }} catch (e) {{}}\n\
             if (el.isContentEditable) {{ if (clear) el.textContent = ''; el.textContent = (el.textContent||'') + text; }}\n\
             else {{ if (clear) el.value = ''; el.value = (el.value||'') + text; }}\n\
             el.dispatchEvent(new Event('input', {{bubbles:true}}));\n\
             el.dispatchEvent(new Event('change', {{bubbles:true}}));\n\
             return {{ok:true, tag:tag, chars:text.length}};\n\
             }})()"
        );
        let value = self.eval_value(session_id, &script).await?;
        unpack_action_value(value)
    }

    async fn js_scroll(
        &self,
        session_id: &str,
        direction: ScrollDirection,
        amount: u32,
    ) -> Result<Value, EngineError> {
        let (dir, amount) = match direction {
            ScrollDirection::Up => ("up", amount),
            ScrollDirection::Down => ("down", amount),
            ScrollDirection::Top => ("top", 0),
            ScrollDirection::Bottom => ("bottom", 0),
        };
        let script = format!(
            "(() => {{\n\
             const dir = {dir:?}; const amount = {amount};\n\
             const root = document.scrollingElement || document.documentElement;\n\
             if (dir === 'top') window.scrollTo(0, 0);\n\
             else if (dir === 'bottom') window.scrollTo(0, Math.max(0, (root ? root.scrollHeight : 0) - window.innerHeight));\n\
             else if (dir === 'up') window.scrollBy(0, -amount);\n\
             else window.scrollBy(0, amount);\n\
             return {{ok:true, direction:dir, x:Math.round(window.scrollX), y:Math.round(window.scrollY)}};\n\
             }})()"
        );
        let value = self.eval_value(session_id, &script).await?;
        unpack_action_value(value)
    }

    async fn wait_for_element(
        &self,
        session_id: &str,
        selector: &str,
        state: WaitState,
        timeout_ms: u64,
    ) -> Result<Value, EngineError> {
        let sel = js_string(selector);
        let state_name = match state {
            WaitState::Visible => "visible",
            WaitState::Attached => "attached",
            WaitState::Hidden => "hidden",
            WaitState::Detached => "detached",
        };
        let script = format!(
            "(() => {{\n\
             const sel = {sel}; const state = {state_name:?};\n\
             const isVisible = (el) => {{ if (!el) return false; const s = window.getComputedStyle(el); if (!s || s.display === 'none' || s.visibility === 'hidden' || s.visibility === 'collapse') return false; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; }};\n\
             let el;\n\
             try {{ el = document.querySelector(sel); }} catch (e) {{ return {{ok:false, code:'invalid_selector', message:'invalid CSS selector'}}; }}\n\
             let matched = false;\n\
             if (state === 'attached') matched = !!el;\n\
             else if (state === 'detached') matched = !el;\n\
             else if (state === 'visible') matched = isVisible(el);\n\
             else matched = !el || !isVisible(el);\n\
             return {{ok:true, matched:matched}};\n\
             }})()"
        );
        let started = Instant::now();
        let deadline = started + Duration::from_millis(timeout_ms);
        loop {
            let value = self.eval_value(session_id, &script).await?;
            let unpacked = unpack_action_value(value)?;
            if unpacked.get("matched").and_then(Value::as_bool) == Some(true) {
                return Ok(json!({
                    "selector": selector,
                    "state": state_name,
                    "waited_ms": started.elapsed().as_millis() as u64,
                }));
            }
            if Instant::now() >= deadline {
                return Err(EngineError::Timeout(format!(
                    "wait_for timed out after {timeout_ms}ms waiting for element to become {state_name}"
                )));
            }
            sleep(POLL_INTERVAL).await;
        }
    }

    async fn js_select(
        &self,
        session_id: &str,
        selector: &str,
        value: Option<&str>,
        label: Option<&str>,
        index: Option<u32>,
    ) -> Result<Value, EngineError> {
        let sel = js_string(selector);
        let value_js = value.map(js_string).unwrap_or_else(|| "null".to_string());
        let label_js = label.map(js_string).unwrap_or_else(|| "null".to_string());
        let index_js = index
            .map(|i| i.to_string())
            .unwrap_or_else(|| "null".to_string());
        let script = format!(
            "(() => {{\n\
             const sel = {sel}; const wantValue = {value_js}; const wantLabel = {label_js}; const wantIndex = {index_js};\n\
             let el;\n\
             try {{ el = document.querySelector(sel); }} catch (e) {{ return {{ok:false, code:'invalid_selector', message:'invalid CSS selector'}}; }}\n\
             if (!el) return {{ok:false, code:'element_not_found', message:'no element matches selector'}};\n\
             if (String(el.tagName||'').toLowerCase() !== 'select') return {{ok:false, code:'action_failed', message:'element is not a select element'}};\n\
             if (el.disabled === true) return {{ok:false, code:'action_failed', message:'element is disabled'}};\n\
             const options = Array.from(el.options || []);\n\
             let idx = -1;\n\
             if (wantValue !== null) idx = options.findIndex(o => o.value === wantValue);\n\
             else if (wantLabel !== null) idx = options.findIndex(o => (o.label || '').trim() === wantLabel || (o.textContent || '').trim() === wantLabel);\n\
             else if (wantIndex !== null) idx = wantIndex;\n\
             if (idx < 0 || idx >= options.length) return {{ok:false, code:'action_failed', message:'no matching option found'}};\n\
             el.selectedIndex = idx;\n\
             el.dispatchEvent(new Event('input', {{bubbles:true}}));\n\
             el.dispatchEvent(new Event('change', {{bubbles:true}}));\n\
             return {{ok:true, selected_index:idx, selected_value:options[idx].value, selected_label:(options[idx].label || options[idx].textContent || '').trim()}};\n\
             }})()"
        );
        let value = self.eval_value(session_id, &script).await?;
        unpack_action_value(value)
    }

    async fn press_key(
        &self,
        session_id: &str,
        key: &str,
        selector: Option<&str>,
    ) -> Result<(), EngineError> {
        if let Some(selector) = selector {
            let sel = js_string(selector);
            let script = format!(
                "(() => {{\n\
                 const sel = {sel};\n\
                 let el;\n\
                 try {{ el = document.querySelector(sel); }} catch (e) {{ return {{ok:false, code:'invalid_selector', message:'invalid CSS selector'}}; }}\n\
                 if (!el) return {{ok:false, code:'element_not_found', message:'no element matches selector'}};\n\
                 try {{ el.focus({{preventScroll:true}}); }} catch (e) {{}}\n\
                 return {{ok:true}};\n\
                 }})()"
            );
            let value = self.eval_value(session_id, &script).await?;
            unpack_action_value(value)?;
        }
        let spec = key_spec(key).ok_or_else(|| {
            EngineError::InvalidConfiguration(format!("unsupported key for press_key: {key}"))
        })?;
        let cdp = self.cdp()?;
        let mut down = json!({
            "type": "keyDown",
            "key": spec.key,
            "code": spec.code,
            "windowsVirtualKeyCode": spec.vk,
            "nativeVirtualKeyCode": spec.vk,
        });
        if let Some(text) = &spec.text {
            down["text"] = Value::String(text.clone());
            down["unmodifiedText"] = Value::String(text.clone());
        }
        cdp.send("Input.dispatchKeyEvent", down, Some(session_id))
            .await?;
        let up = json!({
            "type": "keyUp",
            "key": spec.key,
            "code": spec.code,
            "windowsVirtualKeyCode": spec.vk,
            "nativeVirtualKeyCode": spec.vk,
        });
        cdp.send("Input.dispatchKeyEvent", up, Some(session_id))
            .await?;
        Ok(())
    }

    async fn fill_form(
        &self,
        session_id: &str,
        fields: &[FormField],
    ) -> Result<Value, EngineError> {
        for field in fields {
            self.js_type(session_id, &field.selector, &field.text, true)
                .await?;
        }
        Ok(json!({
            "filled": fields.len(),
            "selectors": fields.iter().map(|f| f.selector.clone()).collect::<Vec<_>>(),
        }))
    }

    async fn js_submit_form(&self, session_id: &str, selector: &str) -> Result<Value, EngineError> {
        let sel = js_string(selector);
        let script = format!(
            "(() => {{\n\
             const sel = {sel};\n\
             let el;\n\
             try {{ el = document.querySelector(sel); }} catch (e) {{ return {{ok:false, code:'invalid_selector', message:'invalid CSS selector'}}; }}\n\
             if (!el) return {{ok:false, code:'element_not_found', message:'no element matches selector'}};\n\
             if (String(el.tagName||'').toLowerCase() === 'form') {{\n\
               if (typeof el.requestSubmit === 'function') el.requestSubmit(); else el.submit();\n\
               return {{ok:true, method:'requestSubmit', tag:'form'}};\n\
             }}\n\
             if (el.disabled === true) return {{ok:false, code:'action_failed', message:'element is disabled'}};\n\
             el.scrollIntoView({{block:'center', inline:'center'}});\n\
             try {{ el.focus({{preventScroll:true}}); }} catch (e) {{}}\n\
             el.click();\n\
             return {{ok:true, method:'click', tag:String(el.tagName||'').toLowerCase()}};\n\
             }})()"
        );
        let value = self.eval_value(session_id, &script).await?;
        unpack_action_value(value)
    }

    async fn js_paginate(
        &self,
        session_id: &str,
        selector: Option<&str>,
    ) -> Result<Value, EngineError> {
        let explicit = selector
            .map(js_string)
            .unwrap_or_else(|| "null".to_string());
        let script = format!(
            "(() => {{\n\
             const explicit = {explicit};\n\
             const tryClick = (el, used) => {{\n\
               if (!el) return null;\n\
               if (el.disabled === true || el.getAttribute('aria-disabled') === 'true') return null;\n\
               el.scrollIntoView({{block:'center', inline:'center'}});\n\
               try {{ el.focus({{preventScroll:true}}); }} catch (e) {{}}\n\
               el.click();\n\
               return {{ok:true, selector_used:used, text:String(el.textContent||'').trim().slice(0,80)}};\n\
             }};\n\
             if (explicit !== null) {{\n\
               let el;\n\
               try {{ el = document.querySelector(explicit); }} catch (e) {{ return {{ok:false, code:'invalid_selector', message:'invalid CSS selector'}}; }}\n\
               if (!el) return {{ok:false, code:'element_not_found', message:'no element matches selector'}};\n\
               const clicked = tryClick(el, explicit);\n\
               if (!clicked) return {{ok:false, code:'action_failed', message:'pagination control is disabled'}};\n\
               return clicked;\n\
             }}\n\
             const candidates = ['a[rel=\"next\"]','area[rel=\"next\"]'];\n\
             for (const c of candidates) {{\n\
               let el; try {{ el = document.querySelector(c); }} catch (e) {{ continue; }}\n\
               const clicked = tryClick(el, c);\n\
               if (clicked) return clicked;\n\
             }}\n\
             return {{ok:false, code:'element_not_found', message:'no rel=next pagination link found; pass an explicit selector'}};\n\
             }})()"
        );
        let value = self.eval_value(session_id, &script).await?;
        unpack_action_value(value)
    }

    async fn settle_after_navigation(&self, session_id: &str) {
        sleep(Duration::from_millis(180)).await;
        let deadline = Instant::now() + Duration::from_secs(6);
        loop {
            let ready = self
                .eval_value(session_id, "document.readyState")
                .await
                .ok()
                .and_then(|v| v.as_str().map(str::to_string))
                .unwrap_or_default();
            if ready == "complete" || Instant::now() >= deadline {
                break;
            }
            sleep(POLL_INTERVAL).await;
        }
    }

    async fn cleanup(&mut self) {
        if let Ok(cdp) = self.cdp() {
            for handle in self.pages.values() {
                let _ = cdp
                    .send(
                        "Target.closeTarget",
                        json!({ "targetId": handle.target_id }),
                        None,
                    )
                    .await;
            }
            cdp.shutdown().await;
        }
        self.pages.clear();
        self.cdp = None;
        if let Some(mut child) = self.child.take() {
            let _ = child.start_kill();
            let _ = tokio::time::timeout(Duration::from_secs(5), child.wait()).await;
        }
        if let Some(dir) = self.profile_dir.take() {
            for _ in 0..5 {
                if std::fs::remove_dir_all(&dir).is_ok() || !dir.exists() {
                    break;
                }
                sleep(Duration::from_millis(150)).await;
            }
        }
    }
}

#[async_trait]
impl BrowserEngine for ChromiumCdpEngine {
    fn kind(&self) -> EngineKind {
        EngineKind::Chromium
    }

    fn capabilities(&self) -> EngineCapabilities {
        EngineCapabilities {
            engine: EngineKind::Chromium.as_str().to_string(),
            browser_path: self.browser_path.as_ref().map(|p| p.display().to_string()),
            browser_version: self.browser_version.clone(),
            stealth_compatibility_mode: self
                .config
                .as_ref()
                .map(|c| c.stealth_compatibility_mode)
                .unwrap_or(false),
            pages: self.pages.len(),
        }
    }

    async fn launch(&mut self, config: &LaunchConfig) -> Result<(), EngineError> {
        if self.cdp.is_some() {
            return Ok(());
        }
        if config.engine != EngineKind::Chromium {
            return Err(EngineError::InvalidConfiguration(format!(
                "ChromiumCdpEngine cannot launch engine '{}'",
                config.engine
            )));
        }
        let path = find_browser_path().ok_or_else(|| {
            EngineError::InvalidConfiguration(
                "no Chromium-based browser found (install Chrome/Edge or set MERIDIAN_CHROMIUM_PATH)"
                    .into(),
            )
        })?;
        let profile_dir = std::env::temp_dir().join(unique_id("meridian-profile"));
        std::fs::create_dir_all(&profile_dir).map_err(|e| {
            EngineError::Browser(format!("cannot create temporary browser profile: {e}"))
        })?;

        let mut command = Command::new(&path);
        command
            .arg("--remote-debugging-port=0")
            .arg(format!("--user-data-dir={}", profile_dir.display()))
            .arg(format!("--window-size={VIEWPORT_WIDTH},{VIEWPORT_HEIGHT}"))
            .args([
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-extensions",
                "--disable-component-update",
                "--disable-default-apps",
                "--disable-background-mode",
                "--mute-audio",
                "--lang=en-US",
                "--hide-scrollbars",
                "--disable-features=Translate,MediaRouter,OptimizationHints",
            ])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        if config.headless {
            command.arg("--headless=new");
        }
        #[cfg(windows)]
        {
            // CREATE_NO_WINDOW: do not flash a console window for the browser process.
            command.creation_flags(0x0800_0000);
        }

        let mut child = command.spawn().map_err(|e| {
            let _ = std::fs::remove_dir_all(&profile_dir);
            EngineError::Browser(format!("failed to start browser '{}': {e}", path.display()))
        })?;

        let port_file = profile_dir.join("DevToolsActivePort");
        let deadline = Instant::now() + LAUNCH_TIMEOUT;
        let mut last_error = String::from("DevToolsActivePort was not written");
        let mut connected: Option<CdpConnection> = None;
        while Instant::now() < deadline {
            if let Some((port, ws_path)) = read_devtools_port(&port_file) {
                let ws_url = format!("ws://127.0.0.1:{port}{ws_path}");
                match CdpConnection::connect(&ws_url).await {
                    Ok(cdp) => {
                        connected = Some(cdp);
                        break;
                    }
                    Err(err) => last_error = err.to_string(),
                }
            }
            match child.try_wait() {
                Ok(Some(status)) => {
                    last_error = format!("browser exited before DevTools was ready ({status})");
                    break;
                }
                Ok(None) => {}
                Err(err) => {
                    last_error = format!("failed to poll browser process: {err}");
                    break;
                }
            }
            sleep(POLL_INTERVAL).await;
        }

        let Some(cdp) = connected else {
            let _ = child.start_kill();
            let _ = tokio::time::timeout(Duration::from_secs(5), child.wait()).await;
            let _ = std::fs::remove_dir_all(&profile_dir);
            return Err(if Instant::now() >= deadline {
                EngineError::Timeout(format!("browser did not expose CDP in time: {last_error}"))
            } else {
                EngineError::Browser(format!("browser launch failed: {last_error}"))
            });
        };

        let version = cdp
            .send("Browser.getVersion", json!({}), None)
            .await
            .ok()
            .and_then(|v| v.get("product").and_then(Value::as_str).map(str::to_string));

        self.browser_path = Some(path);
        self.browser_version = version;
        self.profile_dir = Some(profile_dir);
        self.child = Some(child);
        self.cdp = Some(Arc::new(cdp));
        self.config = Some(config.clone());
        self.pages.clear();
        self.page_counter = 0;
        Ok(())
    }

    async fn new_page(
        &mut self,
        url: Option<&str>,
        wait_until: WaitUntil,
    ) -> Result<String, EngineError> {
        let cdp = self.cdp()?;
        let created = cdp
            .send("Target.createTarget", json!({ "url": "about:blank" }), None)
            .await?;
        let target_id = created
            .get("targetId")
            .and_then(Value::as_str)
            .ok_or_else(|| EngineError::Browser("Target.createTarget returned no targetId".into()))?
            .to_string();
        let attached = cdp
            .send(
                "Target.attachToTarget",
                json!({ "targetId": target_id, "flatten": true }),
                None,
            )
            .await?;
        let session_id = attached
            .get("sessionId")
            .and_then(Value::as_str)
            .ok_or_else(|| {
                EngineError::Browser("Target.attachToTarget returned no sessionId".into())
            })?
            .to_string();

        cdp.send("Page.enable", json!({}), Some(&session_id))
            .await?;
        cdp.send("Runtime.enable", json!({}), Some(&session_id))
            .await?;
        if self
            .config
            .as_ref()
            .is_some_and(|c| c.block_non_essential_assets)
        {
            // Read-only low-RAM mode: block images, fonts and media requests before the
            // first navigation. HTML, CSS and JavaScript remain untouched.
            cdp.send("Network.enable", json!({}), Some(&session_id))
                .await?;
            cdp.send(
                "Network.setBlockedURLs",
                json!({ "urls": BLOCKED_ASSET_PATTERNS }),
                Some(&session_id),
            )
            .await?;
        }
        // Fixed desktop viewport so screenshots and layout are deterministic (the OS
        // window size includes browser frame, so it cannot be relied on).
        cdp.send(
            "Emulation.setDeviceMetricsOverride",
            json!({
                "width": VIEWPORT_WIDTH,
                "height": VIEWPORT_HEIGHT,
                "deviceScaleFactor": 1,
                "mobile": false,
            }),
            Some(&session_id),
        )
        .await?;

        if self
            .config
            .as_ref()
            .is_some_and(|c| c.stealth_compatibility_mode)
        {
            // Compatibility only: present the regular desktop User-Agent instead of
            // Chromium's "HeadlessChrome" token. Nothing else is spoofed.
            if let Some(user_agent) = self.browser_version.as_deref().and_then(desktop_user_agent) {
                cdp.send(
                    "Emulation.setUserAgentOverride",
                    json!({
                        "userAgent": user_agent,
                        "acceptLanguage": "en-US,en;q=0.9",
                        "platform": "Win32",
                    }),
                    Some(&session_id),
                )
                .await?;
            }
        }

        self.page_counter += 1;
        let page_id = format!("page-{}", self.page_counter);
        self.pages.insert(
            page_id.clone(),
            PageHandle {
                target_id,
                session_id,
                created_seq: self.page_counter,
                last_activity_ms: AtomicU64::new(now_ms()),
            },
        );
        // Evict only after the new target exists so a failed page creation never destroys
        // an existing page, and evict by least-recent activity rather than creation order.
        self.evict_lru_pages().await;

        if let Some(target_url) = url {
            self.navigate(&page_id, target_url, wait_until).await?;
        }
        Ok(page_id)
    }

    async fn navigate(
        &mut self,
        page_id: &str,
        url: &str,
        wait_until: WaitUntil,
    ) -> Result<NavigationResult, EngineError> {
        let validated = validate_navigation_url(url, self.allow_private_hosts).await?;
        let cdp = self.cdp()?;
        let (target_id, session_id) = {
            let handle = self.page(page_id)?;
            (handle.target_id.clone(), handle.session_id.clone())
        };
        let started = Instant::now();
        let response = cdp
            .send(
                "Page.navigate",
                json!({ "url": validated.as_str(), "frameId": target_id_or_frame(&cdp, &target_id, &session_id).await? }),
                Some(&session_id),
            )
            .await?;
        if let Some(error_text) = response.get("errorText").and_then(Value::as_str) {
            return Err(EngineError::Navigation(format!(
                "navigation to {validated} failed: {error_text}"
            )));
        }

        self.wait_until_ready(page_id, wait_until, DEFAULT_NAVIGATION_TIMEOUT_MS)
            .await?;
        let info = self.page_info(page_id).await?;
        Ok(NavigationResult {
            page_id: page_id.to_string(),
            url: info.url,
            title: info.title,
            elapsed_ms: started.elapsed().as_millis() as u64,
            wait_until,
        })
    }

    async fn evaluate(&mut self, page_id: &str, script: &str) -> Result<Value, EngineError> {
        if script.len() > 200_000 {
            return Err(EngineError::InvalidConfiguration(
                "script exceeds the 200,000 character limit".into(),
            ));
        }
        let session_id = self.page(page_id)?.session_id.clone();
        self.eval_value(&session_id, script).await
    }

    async fn page_info(&mut self, page_id: &str) -> Result<PageInfo, EngineError> {
        let session_id = self.page(page_id)?.session_id.clone();
        let snapshot = self
            .eval_value(
                &session_id,
                "({ url: location.href, title: document.title, readyState: document.readyState })",
            )
            .await?;
        Ok(PageInfo {
            page_id: page_id.to_string(),
            url: snapshot
                .get("url")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string(),
            title: snapshot
                .get("title")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string(),
            ready_state: snapshot
                .get("readyState")
                .and_then(Value::as_str)
                .unwrap_or("unknown")
                .to_string(),
        })
    }

    async fn dom_html(
        &mut self,
        page_id: &str,
        selector: Option<&str>,
        max_chars: usize,
    ) -> Result<DomResult, EngineError> {
        let session_id = self.page(page_id)?.session_id.clone();
        let selector_json = match selector {
            Some(sel) => serde_json::to_string(sel).unwrap_or_else(|_| "null".to_string()),
            None => "null".to_string(),
        };
        let script = format!(
            "(() => {{\n\
             const sel = {selector_json};\n\
             let el;\n\
             try {{ el = sel ? document.querySelector(sel) : document.documentElement; }} catch (e) {{ return {{ok:false, code:'invalid_selector', message:'invalid CSS selector'}}; }}\n\
             return {{ok:true, html: el ? el.outerHTML : null}};\n\
             }})()"
        );
        let value = self.eval_value(&session_id, &script).await?;
        if value.get("ok").and_then(Value::as_bool) == Some(false) {
            let message = value
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or("invalid CSS selector");
            return Err(EngineError::InvalidConfiguration(message.to_string()));
        }
        let html_value = value.get("html").cloned().unwrap_or(Value::Null);
        let Some(html) = html_value.as_str() else {
            let label = selector.unwrap_or("document");
            return Err(EngineError::Browser(format!(
                "no element matches selector '{label}'"
            )));
        };
        let length = html.chars().count();
        let truncated = length > max_chars;
        let html = if truncated {
            html.chars().take(max_chars).collect()
        } else {
            html.to_string()
        };
        Ok(DomResult {
            page_id: page_id.to_string(),
            selector: selector.map(str::to_string),
            html,
            length,
            truncated,
        })
    }

    async fn accessibility(&mut self, page_id: &str) -> Result<Value, EngineError> {
        let session_id = self.page(page_id)?.session_id.clone();
        let cdp = self.cdp()?;
        cdp.send("Accessibility.enable", json!({}), Some(&session_id))
            .await?;
        let tree = cdp
            .send("Accessibility.getFullAXTree", json!({}), Some(&session_id))
            .await?;
        let nodes: Vec<Value> = tree
            .get("nodes")
            .and_then(Value::as_array)
            .map(|nodes| {
                nodes
                    .iter()
                    .filter(|node| node.get("ignored").and_then(Value::as_bool) != Some(true))
                    .filter_map(|node| {
                        let role = node.pointer("/role/value").and_then(Value::as_str)?;
                        let name = node
                            .pointer("/name/value")
                            .and_then(Value::as_str)
                            .unwrap_or("");
                        if name.is_empty()
                            && !matches!(role, "heading" | "button" | "link" | "textbox")
                        {
                            return None;
                        }
                        Some(json!({ "role": role, "name": name }))
                    })
                    .take(1000)
                    .collect()
            })
            .unwrap_or_default();
        Ok(json!({ "node_count": nodes.len(), "nodes": nodes }))
    }

    async fn screenshot(&mut self, page_id: &str) -> Result<Vec<u8>, EngineError> {
        let session_id = self.page(page_id)?.session_id.clone();
        let cdp = self.cdp()?;
        let response = cdp
            .send(
                "Page.captureScreenshot",
                json!({ "format": "png", "captureBeyondViewport": false }),
                Some(&session_id),
            )
            .await?;
        let data = response
            .get("data")
            .and_then(Value::as_str)
            .ok_or_else(|| EngineError::Browser("screenshot response contained no data".into()))?;
        base64::engine::general_purpose::STANDARD
            .decode(data)
            .map_err(|e| EngineError::Browser(format!("invalid screenshot data: {e}")))
    }

    async fn perform_action(
        &mut self,
        page_id: &str,
        action: BrowserAction,
    ) -> Result<ActionResult, EngineError> {
        action.validate()?;
        let session_id = self.page(page_id)?.session_id.clone();
        let started = Instant::now();
        let action_name = action.name();
        let detail = match action {
            BrowserAction::Click { selector } => {
                let result = self.js_click(&session_id, &selector).await?;
                self.settle_after_navigation(&session_id).await;
                result
            }
            BrowserAction::Type {
                selector,
                text,
                clear,
            } => {
                self.js_type(&session_id, &selector, &text, clear.unwrap_or(true))
                    .await?
            }
            BrowserAction::Scroll { direction, amount } => {
                self.js_scroll(
                    &session_id,
                    direction.unwrap_or(ScrollDirection::Down),
                    amount.unwrap_or(600),
                )
                .await?
            }
            BrowserAction::WaitFor {
                selector,
                state,
                timeout_ms,
            } => {
                self.wait_for_element(
                    &session_id,
                    &selector,
                    state.unwrap_or(WaitState::Visible),
                    timeout_ms.unwrap_or(5_000),
                )
                .await?
            }
            BrowserAction::Select {
                selector,
                value,
                label,
                index,
            } => {
                self.js_select(
                    &session_id,
                    &selector,
                    value.as_deref(),
                    label.as_deref(),
                    index,
                )
                .await?
            }
            BrowserAction::PressKey { key, selector } => {
                self.press_key(&session_id, &key, selector.as_deref())
                    .await?;
                self.settle_after_navigation(&session_id).await;
                json!({ "key": key })
            }
            BrowserAction::FillForm { fields } => self.fill_form(&session_id, &fields).await?,
            BrowserAction::SubmitForm { selector, fields } => {
                let filled = match fields {
                    Some(fields) => Some(self.fill_form(&session_id, &fields).await?),
                    None => None,
                };
                let result = self.js_submit_form(&session_id, &selector).await?;
                self.settle_after_navigation(&session_id).await;
                let mut detail = result;
                if let (Some(obj), Some(filled)) = (detail.as_object_mut(), filled) {
                    obj.insert("fields_filled".to_string(), filled["filled"].clone());
                }
                detail
            }
            BrowserAction::Paginate { selector } => {
                let result = self.js_paginate(&session_id, selector.as_deref()).await?;
                self.settle_after_navigation(&session_id).await;
                result
            }
        };
        let info = self.page_info(page_id).await?;
        Ok(ActionResult {
            page_id: page_id.to_string(),
            action: action_name.to_string(),
            url: info.url,
            title: info.title,
            elapsed_ms: started.elapsed().as_millis() as u64,
            detail,
        })
    }

    async fn close_page(&mut self, page_id: &str) -> Result<(), EngineError> {
        let handle = self
            .pages
            .remove(page_id)
            .ok_or_else(|| EngineError::Browser(format!("unknown page '{page_id}'")))?;
        let cdp = self.cdp()?;
        cdp.send(
            "Target.closeTarget",
            json!({ "targetId": handle.target_id }),
            None,
        )
        .await?;
        Ok(())
    }

    async fn close(&mut self) -> Result<(), EngineError> {
        self.cleanup().await;
        Ok(())
    }

    async fn reap_idle_pages(&mut self, max_idle_seconds: u64) -> Vec<String> {
        if max_idle_seconds == 0 {
            return Vec::new();
        }
        let now = now_ms();
        let cutoff = max_idle_seconds.saturating_mul(1000);
        let expired: Vec<String> = self
            .pages
            .iter()
            .filter(|(_, handle)| {
                now.saturating_sub(handle.last_activity_ms.load(Ordering::Relaxed)) >= cutoff
            })
            .map(|(page_id, _)| page_id.clone())
            .collect();
        for page_id in &expired {
            if let Some(handle) = self.pages.remove(page_id) {
                self.close_target_id(&handle.target_id).await;
            }
        }
        expired
    }

    fn subscribe_cdp(&self) -> Option<broadcast::Receiver<CdpEvent>> {
        self.cdp.as_ref().map(|cdp| cdp.subscribe())
    }
}

fn js_string(value: &str) -> String {
    serde_json::to_string(value).unwrap_or_else(|_| "\"\"".to_string())
}

/// Convert a JS action result into `Ok(detail)` or a typed engine error.
fn unpack_action_value(value: Value) -> Result<Value, EngineError> {
    if value.get("ok").and_then(Value::as_bool) == Some(true) {
        return Ok(value);
    }
    let code = value
        .get("code")
        .and_then(Value::as_str)
        .unwrap_or("action_failed");
    let message = value
        .get("message")
        .and_then(Value::as_str)
        .unwrap_or("browser action failed")
        .to_string();
    match code {
        "element_not_found" => Err(EngineError::ElementNotFound(message)),
        "invalid_selector" => Err(EngineError::InvalidConfiguration(message)),
        "timeout" => Err(EngineError::Timeout(message)),
        _ => Err(EngineError::ActionFailed(message)),
    }
}

struct KeySpec {
    key: String,
    code: String,
    vk: i64,
    text: Option<String>,
}

fn key_spec(key: &str) -> Option<KeySpec> {
    let named: Option<(&str, &str, i64, Option<&str>)> = match key {
        "Enter" => Some(("Enter", "Enter", 13, Some("\r"))),
        "Tab" => Some(("Tab", "Tab", 9, None)),
        "Escape" => Some(("Escape", "Escape", 27, None)),
        "Backspace" => Some(("Backspace", "Backspace", 8, None)),
        "Delete" => Some(("Delete", "Delete", 46, None)),
        "Space" => Some((" ", "Space", 32, Some(" "))),
        "ArrowUp" => Some(("ArrowUp", "ArrowUp", 38, None)),
        "ArrowDown" => Some(("ArrowDown", "ArrowDown", 40, None)),
        "ArrowLeft" => Some(("ArrowLeft", "ArrowLeft", 37, None)),
        "ArrowRight" => Some(("ArrowRight", "ArrowRight", 39, None)),
        "Home" => Some(("Home", "Home", 36, None)),
        "End" => Some(("End", "End", 35, None)),
        "PageUp" => Some(("PageUp", "PageUp", 33, None)),
        "PageDown" => Some(("PageDown", "PageDown", 34, None)),
        _ => None,
    };
    if let Some((k, code, vk, text)) = named {
        return Some(KeySpec {
            key: k.to_string(),
            code: code.to_string(),
            vk,
            text: text.map(str::to_string),
        });
    }
    let mut chars = key.chars();
    let c = chars.next()?;
    if chars.next().is_some() || !(c.is_ascii_alphanumeric() || c == ' ') {
        return None;
    }
    if c == ' ' {
        return Some(KeySpec {
            key: " ".to_string(),
            code: "Space".to_string(),
            vk: 32,
            text: Some(" ".to_string()),
        });
    }
    let upper = c.to_ascii_uppercase();
    let code = if c.is_ascii_digit() {
        format!("Digit{c}")
    } else {
        format!("Key{upper}")
    };
    Some(KeySpec {
        key: c.to_string(),
        code,
        vk: upper as i64,
        text: Some(c.to_string()),
    })
}

/// Resolve the main frame id for a page's CDP session.
async fn target_id_or_frame(
    cdp: &CdpConnection,
    _target_id: &str,
    session_id: &str,
) -> Result<String, EngineError> {
    let tree = cdp
        .send("Page.getFrameTree", json!({}), Some(session_id))
        .await?;
    tree.pointer("/frameTree/frame/id")
        .and_then(Value::as_str)
        .map(str::to_string)
        .ok_or_else(|| EngineError::Browser("Page.getFrameTree returned no frame id".into()))
}

/// Return the browser executable path without launching anything (diagnostics).
pub fn browser_executable() -> Option<PathBuf> {
    find_browser_path()
}

/// Check whether a Chromium browser is installed, optionally with its `--version` output.
///
/// The probe spawns the browser executable once per engine process and caches the
/// result: `/v1/health` is called frequently by the backend and UI, and spawning
/// Chrome/Edge on every health check costs hundreds of milliseconds.
/// Cached process-global browser probe used by `/v1/health` so health checks do not spawn
/// Chrome `--version` on every call. Environment overrides are read on the first call only;
/// session launch still resolves the browser path/arguments live.
pub fn probe_browser() -> Value {
    static CACHED: OnceLock<Value> = OnceLock::new();
    CACHED
        .get_or_init(|| {
            let Some(path) = find_browser_path() else {
                return json!({ "found": false, "path": null, "version": null });
            };
            let version = StdCommand::new(&path)
                .arg("--version")
                .output()
                .ok()
                .map(|out| String::from_utf8_lossy(&out.stdout).trim().to_string())
                .filter(|s| !s.is_empty());
            json!({ "found": true, "path": path.display().to_string(), "version": version })
        })
        .clone()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn desktop_user_agent_strips_headless_token() {
        let ua = desktop_user_agent("HeadlessChrome/159.0.8154.113").unwrap();
        assert!(ua.contains("Chrome/159.0.8154.113"));
        assert!(!ua.contains("Headless"));
        assert!(ua.starts_with("Mozilla/5.0 (Windows NT 10.0; Win64; x64)"));
    }

    #[test]
    fn desktop_user_agent_rejects_unexpected_product() {
        assert!(desktop_user_agent("").is_none());
        assert!(desktop_user_agent("Firefox").is_none());
        assert!(desktop_user_agent("Chrome/abc").is_none());
    }

    #[test]
    fn probe_browser_result_is_cached_and_stable() {
        let first = probe_browser();
        let second = probe_browser();
        assert_eq!(first, second);
        let found = first
            .get("found")
            .and_then(Value::as_bool)
            .expect("probe result must include a boolean found flag");
        if found {
            assert!(first
                .get("path")
                .and_then(Value::as_str)
                .is_some_and(|p| !p.is_empty()));
        } else {
            assert!(first.get("path").is_some_and(|value| value.is_null()));
        }
        assert!(first.get("version").is_some());
    }

    #[test]
    fn lru_page_victim_prefers_least_recent_activity_then_oldest_creation() {
        let make = |target: &str, created_seq: u64, activity: u64| PageHandle {
            target_id: target.to_string(),
            session_id: "cdp-session".to_string(),
            created_seq,
            last_activity_ms: AtomicU64::new(activity),
        };
        let mut pages = HashMap::new();
        pages.insert("newer-but-idle".to_string(), make("t1", 2, 100));
        pages.insert("older-but-active".to_string(), make("t2", 1, 500));
        // Least-recently-active wins even when it was created later.
        assert_eq!(lru_page_victim(&pages).as_deref(), Some("newer-but-idle"));
        // Equal activity falls back to creation order.
        pages.insert("older-but-active".to_string(), make("t2", 1, 100));
        assert_eq!(lru_page_victim(&pages).as_deref(), Some("older-but-active"));
        assert_eq!(lru_page_victim(&HashMap::new()), None);
    }

    #[test]
    fn devtools_active_port_requires_two_valid_lines() {
        let dir = std::env::temp_dir().join(unique_id("meridian-test-port"));
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("DevToolsActivePort");
        std::fs::write(&file, "9222\n/devtools/browser/abc\n").unwrap();
        assert_eq!(
            read_devtools_port(&file),
            Some((9222, "/devtools/browser/abc".to_string()))
        );
        std::fs::write(&file, "0\n/devtools/browser/abc\n").unwrap();
        assert_eq!(read_devtools_port(&file), None);
        std::fs::write(&file, "not-a-port\n").unwrap();
        assert_eq!(read_devtools_port(&file), None);
        assert_eq!(read_devtools_port(&dir.join("missing")), None);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
