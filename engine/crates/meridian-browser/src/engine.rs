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

    /// Close a single page.
    async fn close_page(&mut self, page_id: &str) -> Result<(), EngineError>;

    /// Close every page and terminate the browser process.
    async fn close(&mut self) -> Result<(), EngineError>;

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
}
