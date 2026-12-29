//! URL validation / SSRF policy shared by the engine and its callers.

use std::net::IpAddr;

use url::{Host, Url};

use crate::EngineError;

/// Cloud metadata endpoints are always blocked, even in test mode.
fn is_always_blocked(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => v4 == std::net::Ipv4Addr::new(169, 254, 169, 254),
        IpAddr::V6(_) => false,
    }
}

fn is_private_or_local(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            v4.is_loopback()
                || v4.is_private()
                || v4.is_link_local()
                || v4.is_unspecified()
                || v4.is_broadcast()
                || v4.is_multicast()
                || v4.octets()[0] == 0
        }
        IpAddr::V6(v6) => {
            v6.is_loopback()
                || v6.is_unspecified()
                || v6.is_unique_local()
                || v6.is_unicast_link_local()
        }
    }
}

fn host_is_always_blocked(host: &str) -> bool {
    let h = host.trim_end_matches('.').to_ascii_lowercase();
    h == "metadata.google.internal" || h == "metadata.goog" || h.ends_with(".internal")
}

/// Validate a URL that the browser is about to open.
///
/// Rules:
/// - `http` and `https` schemes only (blocks `file:`, `javascript:`, `data:`, `chrome:`, ...).
/// - No embedded credentials (`user:pass@host`).
/// - Literal IPs and hostnames that resolve to loopback/private/link-local addresses are
///   blocked unless `allow_private_hosts` is enabled (used only for local test fixtures).
/// - Cloud metadata addresses/hostnames are blocked even when private hosts are allowed.
pub async fn validate_navigation_url(
    input: &str,
    allow_private_hosts: bool,
) -> Result<Url, EngineError> {
    let trimmed = input.trim();
    if trimmed.is_empty() {
        return Err(EngineError::InvalidUrl("URL is empty".into()));
    }
    if trimmed.len() > 2048 {
        return Err(EngineError::InvalidUrl("URL is too long".into()));
    }
    let parsed =
        Url::parse(trimmed).map_err(|e| EngineError::InvalidUrl(format!("invalid URL: {e}")))?;

    match parsed.scheme() {
        "http" | "https" => {}
        other => {
            return Err(EngineError::InvalidUrl(format!(
                "scheme '{other}' is not allowed (only http/https)"
            )))
        }
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(EngineError::InvalidUrl(
            "URLs containing credentials are not allowed".into(),
        ));
    }
    let host = parsed
        .host()
        .ok_or_else(|| EngineError::InvalidUrl("URL has no host".into()))?;

    match host {
        Host::Ipv4(ip) => {
            let addr = IpAddr::V4(ip);
            if is_always_blocked(addr) {
                return Err(EngineError::InvalidUrl("blocked metadata address".into()));
            }
            if !allow_private_hosts && is_private_or_local(addr) {
                return Err(EngineError::InvalidUrl(
                    "private/loopback addresses are not allowed".into(),
                ));
            }
        }
        Host::Ipv6(ip) => {
            let addr = IpAddr::V6(ip);
            if !allow_private_hosts && is_private_or_local(addr) {
                return Err(EngineError::InvalidUrl(
                    "private/loopback addresses are not allowed".into(),
                ));
            }
        }
        Host::Domain(domain) => {
            let lower = domain.trim_end_matches('.').to_ascii_lowercase();
            if host_is_always_blocked(&lower) {
                return Err(EngineError::InvalidUrl("blocked metadata hostname".into()));
            }
            let local_name = lower == "localhost" || lower.ends_with(".localhost");
            if local_name && !allow_private_hosts {
                return Err(EngineError::InvalidUrl(
                    "localhost is not allowed (private addresses are blocked)".into(),
                ));
            }
            if !allow_private_hosts {
                let port = parsed.port_or_known_default().unwrap_or(80);
                let lookup = tokio::net::lookup_host((lower.as_str(), port))
                    .await
                    .map_err(|e| EngineError::InvalidUrl(format!("cannot resolve host: {e}")))?;
                for addr in lookup {
                    if is_always_blocked(addr.ip()) || is_private_or_local(addr.ip()) {
                        return Err(EngineError::InvalidUrl(
                            "host resolves to a private/loopback address".into(),
                        ));
                    }
                }
            }
        }
    }

    Ok(parsed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn accepts_public_https_urls() {
        assert!(
            validate_navigation_url("https://example.com/path?q=1", false)
                .await
                .is_ok()
        );
        assert!(validate_navigation_url("http://example.com", false)
            .await
            .is_ok());
    }

    #[tokio::test]
    async fn blocks_non_http_schemes() {
        for url in [
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
            "data:text/html,<h1>x</h1>",
            "chrome://settings",
            "ftp://example.com/file",
        ] {
            let err = validate_navigation_url(url, true).await.unwrap_err();
            assert!(
                matches!(err, EngineError::InvalidUrl(_)),
                "{url} should be blocked"
            );
        }
    }

    #[tokio::test]
    async fn blocks_credentials_in_url() {
        let err = validate_navigation_url("https://user:pass@example.com/", false)
            .await
            .unwrap_err();
        assert!(matches!(err, EngineError::InvalidUrl(_)));
    }

    #[tokio::test]
    async fn private_and_loopback_blocked_by_default() {
        for url in [
            "http://127.0.0.1:8080/",
            "http://localhost:3000/",
            "http://10.0.0.5/",
            "http://192.168.1.1/",
            "http://172.16.0.1/",
            "http://[::1]/",
            "http://169.254.10.10/",
        ] {
            assert!(
                validate_navigation_url(url, false).await.is_err(),
                "{url} should be blocked"
            );
        }
    }

    #[tokio::test]
    async fn private_hosts_allowed_for_fixtures_but_metadata_never() {
        assert!(validate_navigation_url("http://127.0.0.1:8080/", true)
            .await
            .is_ok());
        assert!(validate_navigation_url("http://localhost:3000/", true)
            .await
            .is_ok());
        assert!(
            validate_navigation_url("http://169.254.169.254/latest/meta-data/", true)
                .await
                .is_err()
        );
        assert!(
            validate_navigation_url("http://metadata.google.internal/", true)
                .await
                .is_err()
        );
    }

    #[tokio::test]
    async fn rejects_empty_and_invalid() {
        assert!(validate_navigation_url("", false).await.is_err());
        assert!(validate_navigation_url("not a url", false).await.is_err());
    }
}
