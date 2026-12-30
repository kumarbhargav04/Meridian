//! Obscura engine adapter — evaluation status is reported honestly.
//!
//! Phase 2 evaluation outcome: Obscura is **not installed** on the development
//! machine and no stable, documented automation protocol could be verified for it
//! in this phase. Rather than pretending compatibility, this adapter:
//!
//! - reports whether an Obscura binary is configured via `MERIDIAN_OBSCURA_BIN`,
//! - returns a typed [`EngineError::Unsupported`] error when a session is asked to
//!   launch with `engine = "obscura"`.
//!
//! Chromium (Chrome/Edge via CDP) is the supported engine. If Obscura becomes
//! available later, a real adapter can implement [`BrowserEngine`] without any
//! change to the HTTP layer or the Python client.

use async_trait::async_trait;
use serde_json::Value;

use crate::engine::{
    ActionResult, BrowserAction, BrowserEngine, EngineCapabilities, NavigationResult, PageInfo,
    WaitUntil,
};
use crate::{EngineError, EngineKind, LaunchConfig};

pub struct ObscuraEngine {
    allow_private_hosts: bool,
}

impl ObscuraEngine {
    pub fn new(allow_private_hosts: bool) -> Self {
        Self {
            allow_private_hosts,
        }
    }

    pub fn configured_binary() -> Option<String> {
        std::env::var("MERIDIAN_OBSCURA_BIN")
            .ok()
            .map(|v| v.trim().to_string())
            .filter(|v| !v.is_empty())
    }

    fn unsupported() -> EngineError {
        match Self::configured_binary() {
            Some(path) => EngineError::Unsupported(format!(
                "Obscura binary configured at '{path}' but the Obscura adapter is not implemented (evaluation incomplete in Phase 2); use engine 'chromium'"
            )),
            None => EngineError::Unsupported(
                "Obscura is not installed (set MERIDIAN_OBSCURA_BIN after installing it) and its adapter is not implemented; use engine 'chromium'"
                    .into(),
            ),
        }
    }

    #[allow(dead_code)]
    pub fn allows_private_hosts(&self) -> bool {
        self.allow_private_hosts
    }
}

#[async_trait]
impl BrowserEngine for ObscuraEngine {
    fn kind(&self) -> EngineKind {
        EngineKind::Obscura
    }

    fn capabilities(&self) -> EngineCapabilities {
        EngineCapabilities {
            engine: EngineKind::Obscura.as_str().to_string(),
            browser_path: Self::configured_binary(),
            browser_version: None,
            stealth_compatibility_mode: false,
            pages: 0,
        }
    }

    async fn launch(&mut self, _config: &LaunchConfig) -> Result<(), EngineError> {
        Err(Self::unsupported())
    }

    async fn new_page(
        &mut self,
        _url: Option<&str>,
        _wait_until: WaitUntil,
    ) -> Result<String, EngineError> {
        Err(Self::unsupported())
    }

    async fn navigate(
        &mut self,
        _page_id: &str,
        _url: &str,
        _wait_until: WaitUntil,
    ) -> Result<NavigationResult, EngineError> {
        Err(Self::unsupported())
    }

    async fn evaluate(&mut self, _page_id: &str, _script: &str) -> Result<Value, EngineError> {
        Err(Self::unsupported())
    }

    async fn page_info(&mut self, _page_id: &str) -> Result<PageInfo, EngineError> {
        Err(Self::unsupported())
    }

    async fn dom_html(
        &mut self,
        _page_id: &str,
        _selector: Option<&str>,
        _max_chars: usize,
    ) -> Result<crate::engine::DomResult, EngineError> {
        Err(Self::unsupported())
    }

    async fn accessibility(&mut self, _page_id: &str) -> Result<Value, EngineError> {
        Err(Self::unsupported())
    }

    async fn screenshot(&mut self, _page_id: &str) -> Result<Vec<u8>, EngineError> {
        Err(Self::unsupported())
    }

    async fn perform_action(
        &mut self,
        _page_id: &str,
        _action: BrowserAction,
    ) -> Result<ActionResult, EngineError> {
        Err(Self::unsupported())
    }

    async fn close_page(&mut self, _page_id: &str) -> Result<(), EngineError> {
        Err(Self::unsupported())
    }

    async fn close(&mut self) -> Result<(), EngineError> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn obscura_launch_is_reported_as_unsupported() {
        let mut engine = ObscuraEngine::new(false);
        let err = engine.launch(&LaunchConfig::default()).await.unwrap_err();
        assert!(matches!(err, EngineError::Unsupported(_)));
        assert_eq!(engine.kind(), EngineKind::Obscura);
    }
}
