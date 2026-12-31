//! Browser engine abstraction for Meridian.
//!
//! - Shared vocabulary: engine kinds, launch configuration and typed errors.
//! - [`BrowserEngine`] trait implemented by [`ChromiumCdpEngine`] (Chrome/Edge via CDP)
//!   and [`ObscuraEngine`] (evaluation adapter, currently reports `Unsupported`).
//! - [`url_policy`]: SSRF / scheme validation applied before every navigation.

pub mod cdp;
pub mod chromium;
pub mod engine;
pub mod extract;
pub mod obscura;
pub mod url_policy;

use std::fmt;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

pub use chromium::ChromiumCdpEngine;
pub use engine::{
    unique_id, ActionResult, BrowserAction, BrowserEngine, EngineCapabilities, FormField,
    NavigationResult, PageInfo, ScrollDirection, WaitState, WaitUntil,
};
pub use extract::{
    extract_html, ExtractedPage, Heading, Link, StructuredPage,
    DEFAULT_MAX_CHARS as EXTRACT_DEFAULT_MAX_CHARS, HARD_MAX_CHARS as EXTRACT_HARD_MAX_CHARS,
};
pub use obscura::ObscuraEngine;

/// Which browser implementation a session should use.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EngineKind {
    /// Standard Chromium (Chrome/Edge) controlled through the DevTools Protocol.
    Chromium,
    /// Obscura headless browser (evaluated in Phase 2; adapter reports `Unsupported`).
    Obscura,
}

impl EngineKind {
    pub fn as_str(&self) -> &'static str {
        match self {
            EngineKind::Chromium => "chromium",
            EngineKind::Obscura => "obscura",
        }
    }
}

impl fmt::Display for EngineKind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

impl FromStr for EngineKind {
    type Err = EngineError;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value.trim().to_ascii_lowercase().as_str() {
            "chromium" | "chrome" | "edge" => Ok(EngineKind::Chromium),
            "obscura" => Ok(EngineKind::Obscura),
            other => Err(EngineError::InvalidConfiguration(format!(
                "unknown browser engine '{other}' (expected 'chromium' or 'obscura')"
            ))),
        }
    }
}

/// Configuration for launching a browser session.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LaunchConfig {
    pub engine: EngineKind,
    pub headless: bool,
    /// Stealth Compatibility Mode. OFF by default. Logged for every session.
    /// Must never be used to bypass Cloudflare, CAPTCHA, bot detection, rate limits
    /// or website access controls.
    pub stealth_compatibility_mode: bool,
    /// Read-only / low-RAM option: block non-essential asset requests (images, fonts,
    /// media) while keeping HTML, CSS and JavaScript intact. OFF by default.
    pub block_non_essential_assets: bool,
}

impl Default for LaunchConfig {
    fn default() -> Self {
        Self {
            engine: EngineKind::Chromium,
            headless: true,
            stealth_compatibility_mode: false,
            block_non_essential_assets: false,
        }
    }
}

/// Typed errors returned by browser operations.
#[derive(Debug, thiserror::Error)]
pub enum EngineError {
    #[error("invalid configuration: {0}")]
    InvalidConfiguration(String),
    #[error("invalid URL: {0}")]
    InvalidUrl(String),
    #[error("operation not supported by this engine: {0}")]
    Unsupported(String),
    #[error("navigation failed: {0}")]
    Navigation(String),
    #[error("element not found: {0}")]
    ElementNotFound(String),
    #[error("action failed: {0}")]
    ActionFailed(String),
    #[error("operation timed out: {0}")]
    Timeout(String),
    #[error("browser error: {0}")]
    Browser(String),
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_launch_uses_chromium_and_stealth_off() {
        let config = LaunchConfig::default();
        assert_eq!(config.engine, EngineKind::Chromium);
        assert!(config.headless);
        assert!(!config.stealth_compatibility_mode);
        assert!(!config.block_non_essential_assets);
    }

    #[test]
    fn engine_kind_parses_known_names() {
        assert_eq!(
            "chromium".parse::<EngineKind>().unwrap(),
            EngineKind::Chromium
        );
        assert_eq!(
            "Chrome".parse::<EngineKind>().unwrap(),
            EngineKind::Chromium
        );
        assert_eq!("EDGE".parse::<EngineKind>().unwrap(), EngineKind::Chromium);
        assert_eq!(
            "obscura".parse::<EngineKind>().unwrap(),
            EngineKind::Obscura
        );
    }

    #[test]
    fn engine_kind_rejects_unknown_names() {
        let err = "netscape".parse::<EngineKind>().unwrap_err();
        assert!(matches!(err, EngineError::InvalidConfiguration(_)));
    }

    #[test]
    fn engine_kind_serializes_as_snake_case() {
        let json = serde_json::to_string(&EngineKind::Obscura).unwrap();
        assert_eq!(json, "\"obscura\"");
    }
}
