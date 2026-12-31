use std::net::{IpAddr, SocketAddr};
use std::process::ExitCode;

use meridian_engine::{build_router, AppState, EngineLimits};
use tokio::net::TcpListener;
use tracing_subscriber::EnvFilter;

const MIN_TOKEN_LEN: usize = 16;

fn env_or(key: &str, default: &str) -> String {
    std::env::var(key).unwrap_or_else(|_| default.to_string())
}

#[tokio::main]
async fn main() -> ExitCode {
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .with_target(false)
        .init();

    let host = env_or("MERIDIAN_ENGINE_HOST", "127.0.0.1");
    let port: u16 = match env_or("MERIDIAN_ENGINE_PORT", "8765").parse() {
        Ok(p) => p,
        Err(_) => {
            eprintln!("MERIDIAN_ENGINE_PORT must be a valid port number");
            return ExitCode::from(2);
        }
    };
    let ip: IpAddr = match host.parse() {
        Ok(ip) => ip,
        Err(_) => {
            eprintln!("MERIDIAN_ENGINE_HOST must be an IP address such as 127.0.0.1");
            return ExitCode::from(2);
        }
    };
    // The engine has no TLS and is a local control plane: never expose it off-loopback.
    if !ip.is_loopback() {
        eprintln!("meridian-engine refuses to bind non-loopback address {ip}");
        return ExitCode::from(2);
    }

    let token = env_or("MERIDIAN_ENGINE_TOKEN", "");
    if token.len() < MIN_TOKEN_LEN {
        eprintln!(
            "MERIDIAN_ENGINE_TOKEN is required and must be at least {MIN_TOKEN_LEN} characters"
        );
        return ExitCode::from(2);
    }

    let addr = SocketAddr::new(ip, port);
    let listener = match TcpListener::bind(addr).await {
        Ok(listener) => listener,
        Err(err) => {
            eprintln!("failed to bind {addr}: {err}");
            return ExitCode::from(1);
        }
    };

    tracing::info!(
        address = %addr,
        version = env!("CARGO_PKG_VERSION"),
        "meridian-engine listening (auth required)"
    );

    let allow_private_hosts = matches!(
        env_or("MERIDIAN_ENGINE_ALLOW_PRIVATE_HOSTS", "0").as_str(),
        "1" | "true" | "TRUE" | "yes"
    );
    if allow_private_hosts {
        tracing::warn!(
            "MERIDIAN_ENGINE_ALLOW_PRIVATE_HOSTS is enabled: loopback/private navigation targets are allowed (test fixtures only)"
        );
    }

    let limits = EngineLimits::from_env();
    tracing::info!(
        max_sessions = limits.max_sessions,
        max_pages_per_session = limits.max_pages_per_session,
        session_idle_ttl_seconds = limits.session_idle_ttl_seconds,
        page_idle_ttl_seconds = limits.page_idle_ttl_seconds,
        reap_interval_seconds = limits.reap_interval_seconds,
        "browser lifecycle limits configured"
    );
    let state = AppState::with_limits(token, allow_private_hosts, limits.clone());
    let app = build_router(state.clone());

    // Bounded page/session lifecycle: periodically close idle pages and sessions so a
    // long-running engine never accumulates browser processes or tabs without bound.
    let reaper_state = state.clone();
    let reap_interval = std::time::Duration::from_secs(limits.reap_interval_seconds);
    tokio::spawn(async move {
        let mut ticker = tokio::time::interval(reap_interval);
        ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        ticker.tick().await;
        let mut shutdown_rx = reaper_state.subscribe_shutdown();
        loop {
            tokio::select! {
                _ = ticker.tick() => {
                    let closed = reaper_state.reap_idle().await;
                    if closed > 0 {
                        tracing::info!(sessions_closed = closed, "idle browser sessions reaped");
                    }
                }
                _ = shutdown_rx.changed() => break,
            }
        }
    });

    // Close browser sessions as soon as a shutdown is requested (Ctrl-C or the
    // authenticated /v1/shutdown route) so SSE streams finish and child browsers
    // never outlive the engine.
    let shutdown_state = state.clone();
    let mut shutdown_rx = state.subscribe_shutdown();
    tokio::spawn(async move {
        let _ = shutdown_rx.changed().await;
        shutdown_state.notify_shutdown().await;
    });

    let api_shutdown = state.subscribe_shutdown();
    let graceful = async move {
        let mut api_shutdown = api_shutdown;
        tokio::select! {
            _ = shutdown_signal() => {},
            _ = async { let _ = api_shutdown.changed().await; } => {},
        }
    };

    if let Err(err) = axum::serve(listener, app)
        .with_graceful_shutdown(graceful)
        .await
    {
        eprintln!("server error: {err}");
        state.shutdown_all().await;
        return ExitCode::from(1);
    }
    state.shutdown_all().await;
    tracing::info!("meridian-engine stopped");
    ExitCode::SUCCESS
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let terminate = async {
        if let Ok(mut sig) =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        {
            sig.recv().await;
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();

    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate => {},
    }
}
