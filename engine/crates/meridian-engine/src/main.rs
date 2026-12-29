use std::net::{IpAddr, SocketAddr};
use std::process::ExitCode;

use meridian_engine::{build_router, AppState};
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

    let state = AppState::new(token);
    let app = build_router(state);
    if let Err(err) = axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await
    {
        eprintln!("server error: {err}");
        return ExitCode::from(1);
    }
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
