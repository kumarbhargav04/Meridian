//! `BrowserEngine` abstraction shared by every browser implementation.
//!
//! The engine service talks only to this trait, so Chromium (CDP) and any future
//! Obscura integration are interchangeable from the HTTP layer's point of view.

use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::broadcast;

use crate::cdp::CdpEvent;
use crate::EngineError;

/// When navigation is considered finished.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WaitUntil {
    /// DOMContentLoaded or later.
    DomContentLoaded,
    /// Full `load` event (default).
    #[default]
    Load,
    /// `load` plus a short quiet period with no new resource requests.
    NetworkIdle,
}

/// Descriptive capabilities of a launched engine instance.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct EngineCapabilities {
    pub engine: String,
    pub browser_path: Option<String>,
    pub browser_version: Option<String>,
    pub stealth_compatibility_mode: bool,
    pub pages: usize,
}

/// Live information about a page.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PageInfo {
    pub page_id: String,
    pub url: String,
    pub title: String,
    pub ready_state: String,
}

/// Rendered DOM HTML for a page (optionally scoped to a CSS selector).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DomResult {
    pub page_id: String,
    pub selector: Option<String>,
    pub html: String,
    pub length: usize,
    pub truncated: bool,
}

/// Result of a navigation operation.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NavigationResult {
    pub page_id: String,
    pub url: String,
    pub title: String,
    pub elapsed_ms: u64,
    pub wait_until: WaitUntil,
}

/// Scroll direction for the `scroll` action.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ScrollDirection {
    Up,
    Down,
    Top,
    Bottom,
}

/// Element state to wait for in the `wait_for` action.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WaitState {
    Visible,
    Attached,
    Hidden,
    Detached,
}

/// A single text field used by the form helpers.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FormField {
    pub selector: String,
    pub text: String,
}

/// Typed browser interaction request (Phase 4).
///
/// Every action is validated again by the Python policy gate before it reaches the
/// engine; the engine itself enforces structural limits and never returns typed text.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
pub enum BrowserAction {
    Click {
        selector: String,
    },
    Type {
        selector: String,
        text: String,
        #[serde(default)]
        clear: Option<bool>,
    },
    Scroll {
        #[serde(default)]
        direction: Option<ScrollDirection>,
        #[serde(default)]
        amount: Option<u32>,
    },
    WaitFor {
        selector: String,
        #[serde(default)]
        state: Option<WaitState>,
        #[serde(default)]
        timeout_ms: Option<u64>,
    },
    Select {
        selector: String,
        #[serde(default)]
        value: Option<String>,
        #[serde(default)]
        label: Option<String>,
        #[serde(default)]
        index: Option<u32>,
    },
    PressKey {
        key: String,
        #[serde(default)]
        selector: Option<String>,
    },
    FillForm {
        fields: Vec<FormField>,
    },
    SubmitForm {
        selector: String,
        #[serde(default)]
        fields: Option<Vec<FormField>>,
    },
    Paginate {
        #[serde(default)]
        selector: Option<String>,
    },
}

pub const MAX_SELECTOR_CHARS: usize = 400;
pub const MAX_TYPE_CHARS: usize = 10_000;
pub const MAX_FORM_FIELDS: usize = 50;
pub const MAX_WAIT_TIMEOUT_MS: u64 = 30_000;
pub const MAX_SCROLL_AMOUNT: u32 = 20_000;

/// Keys accepted by the `press_key` action.
pub const ALLOWED_KEYS: [&str; 18] = [
    "Enter",
    "Tab",
    "Escape",
    "Backspace",
    "Delete",
    "Space",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    "a",
    "b",
    "c",
    "d",
];

/// Validate a CSS selector (bounded length, no control characters, non-empty).
pub fn validate_selector(selector: &str) -> Result<(), EngineError> {
    if selector.chars().any(|c| c.is_control() || c == '\0') {
        return Err(EngineError::InvalidConfiguration(
            "selector contains control characters".into(),
        ));
    }
    let trimmed = selector.trim();
    if trimmed.is_empty() {
        return Err(EngineError::InvalidConfiguration(
            "selector must not be empty".into(),
        ));
    }
    if trimmed.chars().count() > MAX_SELECTOR_CHARS {
        return Err(EngineError::InvalidConfiguration(format!(
            "selector exceeds {MAX_SELECTOR_CHARS} characters"
        )));
    }
    Ok(())
}

fn validate_fields(fields: &[FormField]) -> Result<(), EngineError> {
    if fields.is_empty() {
        return Err(EngineError::InvalidConfiguration(
            "fields must contain at least one field".into(),
        ));
    }
    if fields.len() > MAX_FORM_FIELDS {
        return Err(EngineError::InvalidConfiguration(format!(
            "at most {MAX_FORM_FIELDS} fields are allowed"
        )));
    }
    for field in fields {
        validate_selector(&field.selector)?;
        if field.text.chars().count() > MAX_TYPE_CHARS {
            return Err(EngineError::InvalidConfiguration(format!(
                "field text exceeds {MAX_TYPE_CHARS} characters"
            )));
        }
    }
    Ok(())
}

/// Returns true for keys accepted by the engine (named keys or single printable ASCII char).
pub fn is_allowed_key(key: &str) -> bool {
    if key.chars().count() == 1 {
        return key.chars().all(|c| c.is_ascii_graphic() || c == ' ');
    }
    matches!(
        key,
        "Enter"
            | "Tab"
            | "Escape"
            | "Backspace"
            | "Delete"
            | "Space"
            | "ArrowUp"
            | "ArrowDown"
            | "ArrowLeft"
            | "ArrowRight"
            | "Home"
            | "End"
            | "PageUp"
            | "PageDown"
    )
}

impl BrowserAction {
    /// Stable action name without argument values (safe for logs/events).
    pub fn name(&self) -> &'static str {
        match self {
            BrowserAction::Click { .. } => "click",
            BrowserAction::Type { .. } => "type",
            BrowserAction::Scroll { .. } => "scroll",
            BrowserAction::WaitFor { .. } => "wait_for",
            BrowserAction::Select { .. } => "select",
            BrowserAction::PressKey { .. } => "press_key",
            BrowserAction::FillForm { .. } => "fill_form",
            BrowserAction::SubmitForm { .. } => "submit_form",
            BrowserAction::Paginate { .. } => "paginate",
        }
    }

    /// Structural limits enforced by the engine (the Python policy gate runs first).
    pub fn validate(&self) -> Result<(), EngineError> {
        match self {
            BrowserAction::Click { selector } => validate_selector(selector),
            BrowserAction::Type {
                selector,
                text,
                clear: _,
            } => {
                validate_selector(selector)?;
                if text.chars().count() > MAX_TYPE_CHARS {
                    return Err(EngineError::InvalidConfiguration(format!(
                        "text exceeds {MAX_TYPE_CHARS} characters"
                    )));
                }
                Ok(())
            }
            BrowserAction::Scroll {
                direction: _,
                amount,
            } => {
                if let Some(amount) = amount {
                    if *amount == 0 || *amount > MAX_SCROLL_AMOUNT {
                        return Err(EngineError::InvalidConfiguration(format!(
                            "scroll amount must be between 1 and {MAX_SCROLL_AMOUNT}"
                        )));
                    }
                }
                Ok(())
            }
            BrowserAction::WaitFor {
                selector,
                state: _,
                timeout_ms,
            } => {
                validate_selector(selector)?;
                if let Some(timeout) = timeout_ms {
                    if *timeout == 0 || *timeout > MAX_WAIT_TIMEOUT_MS {
                        return Err(EngineError::InvalidConfiguration(format!(
                            "timeout_ms must be between 1 and {MAX_WAIT_TIMEOUT_MS}"
                        )));
                    }
                }
                Ok(())
            }
            BrowserAction::Select {
                selector,
                value,
                label,
                index,
            } => {
                validate_selector(selector)?;
                let choices = usize::from(value.is_some())
                    + usize::from(label.is_some())
                    + usize::from(index.is_some());
                if choices != 1 {
                    return Err(EngineError::InvalidConfiguration(
                        "select requires exactly one of value, label or index".into(),
                    ));
                }
                Ok(())
            }
            BrowserAction::PressKey { key, selector } => {
                if !is_allowed_key(key) {
                    return Err(EngineError::InvalidConfiguration(
                        "unsupported key for press_key".into(),
                    ));
                }
                if let Some(selector) = selector {
                    validate_selector(selector)?;
                }
                Ok(())
            }
            BrowserAction::FillForm { fields } => validate_fields(fields),
            BrowserAction::SubmitForm { selector, fields } => {
                validate_selector(selector)?;
                if let Some(fields) = fields {
                    validate_fields(fields)?;
                }
                Ok(())
            }
            BrowserAction::Paginate { selector } => {
                if let Some(selector) = selector {
                    validate_selector(selector)?;
                }
                Ok(())
            }
        }
    }
}

/// Result of a browser interaction (`detail` never contains typed field values).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ActionResult {
    pub page_id: String,
    pub action: String,
    pub url: String,
    pub title: String,
    pub elapsed_ms: u64,
    pub detail: Value,
}

/// A browser implementation that can host multiple pages.
///
/// Implementations are used behind a mutex per session, so `&mut self` is fine.
#[async_trait]
pub trait BrowserEngine: Send + Sync {
    fn kind(&self) -> crate::EngineKind;

    fn capabilities(&self) -> EngineCapabilities;

    /// Launch the underlying browser process (idempotent).
    async fn launch(&mut self, config: &crate::LaunchConfig) -> Result<(), EngineError>;

    /// Open a new page (`about:blank` unless a URL is given) and return its page id.
    async fn new_page(
        &mut self,
        url: Option<&str>,
        wait_until: WaitUntil,
    ) -> Result<String, EngineError>;

    /// Navigate an existing page and wait according to `wait_until`.
    async fn navigate(
        &mut self,
        page_id: &str,
        url: &str,
        wait_until: WaitUntil,
    ) -> Result<NavigationResult, EngineError>;

    /// Evaluate JavaScript in the page's main world and return the JSON value.
    async fn evaluate(&mut self, page_id: &str, script: &str) -> Result<Value, EngineError>;

    /// Current url, title and ready state of a page.
    async fn page_info(&mut self, page_id: &str) -> Result<PageInfo, EngineError>;

    /// Rendered DOM HTML (full document or the first element matching `selector`),
    /// truncated to `max_chars` characters.
    async fn dom_html(
        &mut self,
        page_id: &str,
        selector: Option<&str>,
        max_chars: usize,
    ) -> Result<DomResult, EngineError>;

    /// Accessibility tree snapshot as `{ "nodes": [{ "role": ..., "name": ... }] }`.
    async fn accessibility(&mut self, page_id: &str) -> Result<Value, EngineError>;

    /// Capture a PNG screenshot of the current viewport/page.
    async fn screenshot(&mut self, page_id: &str) -> Result<Vec<u8>, EngineError>;

    /// Perform a typed browser interaction (click, type, scroll, wait, forms, pagination).
    async fn perform_action(
        &mut self,
        page_id: &str,
        action: BrowserAction,
    ) -> Result<ActionResult, EngineError>;

    /// Close a single page.
    async fn close_page(&mut self, page_id: &str) -> Result<(), EngineError>;

    /// Close every page and terminate the browser process.
    async fn close(&mut self) -> Result<(), EngineError>;

    /// Close pages that have been idle for at least `max_idle_seconds` and return
    /// their page ids (low-RAM lifecycle cleanup). Engines without idle-page tracking
    /// return an empty list.
    async fn reap_idle_pages(&mut self, _max_idle_seconds: u64) -> Vec<String> {
        Vec::new()
    }

    /// Optional raw CDP event stream (Chromium only).
    fn subscribe_cdp(&self) -> Option<broadcast::Receiver<CdpEvent>> {
        None
    }
}

/// Generate a process-unique, URL-safe identifier with the given prefix.
pub fn unique_id(prefix: &str) -> String {
    static COUNTER: AtomicU64 = AtomicU64::new(0);
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let n = COUNTER.fetch_add(1, Ordering::Relaxed);
    format!("{prefix}-{:x}-{:x}", nanos & 0xffff_ffff_ffff, n)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unique_ids_differ() {
        let a = unique_id("s");
        let b = unique_id("s");
        assert_ne!(a, b);
        assert!(a.starts_with("s-"));
    }

    #[test]
    fn wait_until_serializes_snake_case() {
        assert_eq!(
            serde_json::to_string(&WaitUntil::DomContentLoaded).unwrap(),
            "\"dom_content_loaded\""
        );
        assert_eq!(WaitUntil::default(), WaitUntil::Load);
    }

    #[test]
    fn action_deserializes_tagged_snake_case_and_names() {
        let click: BrowserAction =
            serde_json::from_value(serde_json::json!({"action":"click","selector":"#go"})).unwrap();
        assert_eq!(click.name(), "click");
        click.validate().unwrap();
        let wait: BrowserAction = serde_json::from_value(
            serde_json::json!({"action":"wait_for","selector":"#x","state":"visible","timeout_ms":500}),
        )
        .unwrap();
        assert_eq!(wait.name(), "wait_for");
        wait.validate().unwrap();
        let scroll: BrowserAction =
            serde_json::from_value(serde_json::json!({"action":"scroll","direction":"bottom"}))
                .unwrap();
        assert_eq!(scroll.name(), "scroll");
        scroll.validate().unwrap();
        let bad = serde_json::from_value::<BrowserAction>(
            serde_json::json!({"action":"click","selector":"#go","extra":1}),
        );
        assert!(bad.is_err());
    }

    #[test]
    fn action_validation_enforces_limits() {
        assert!(matches!(
            BrowserAction::Click {
                selector: " ".into()
            }
            .validate(),
            Err(EngineError::InvalidConfiguration(_))
        ));
        assert!(BrowserAction::Click {
            selector: "x".repeat(401)
        }
        .validate()
        .is_err());
        assert!(BrowserAction::Type {
            selector: "#q".into(),
            text: "x".repeat(10_001),
            clear: None
        }
        .validate()
        .is_err());
        assert!(BrowserAction::Scroll {
            direction: None,
            amount: Some(0)
        }
        .validate()
        .is_err());
        assert!(BrowserAction::WaitFor {
            selector: "#q".into(),
            state: None,
            timeout_ms: Some(30_001)
        }
        .validate()
        .is_err());
        assert!(BrowserAction::Select {
            selector: "#s".into(),
            value: Some("a".into()),
            label: Some("A".into()),
            index: None
        }
        .validate()
        .is_err());
        assert!(BrowserAction::PressKey {
            key: "F13".into(),
            selector: None
        }
        .validate()
        .is_err());
        assert!(BrowserAction::PressKey {
            key: "Enter".into(),
            selector: None
        }
        .validate()
        .is_ok());
        assert!(BrowserAction::FillForm { fields: vec![] }
            .validate()
            .is_err());
        assert!(BrowserAction::FillForm {
            fields: vec![FormField {
                selector: "#name".into(),
                text: "Meridian".into()
            }]
        }
        .validate()
        .is_ok());
    }
}
