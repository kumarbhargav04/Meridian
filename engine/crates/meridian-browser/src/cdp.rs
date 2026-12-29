//! Minimal async Chrome DevTools Protocol client over WebSocket (loopback only).
//!
//! - Requests are matched to responses by `id` using oneshot channels.
//! - Protocol events (no `id`) are broadcast to subscribers.

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use tokio::sync::{broadcast, mpsc, oneshot, Mutex};
use tokio::task::JoinHandle;
use tokio::time::timeout;
use tokio_tungstenite::tungstenite::Message;

use crate::EngineError;

const DEFAULT_CALL_TIMEOUT: Duration = Duration::from_secs(30);

#[derive(Debug, Clone)]
pub struct CdpEvent {
    pub method: String,
    pub params: Value,
    pub session_id: Option<String>,
}

type PendingMap = HashMap<u64, oneshot::Sender<Result<Value, EngineError>>>;

pub struct CdpConnection {
    outgoing: mpsc::UnboundedSender<Message>,
    pending: Arc<Mutex<PendingMap>>,
    next_id: AtomicU64,
    events_tx: broadcast::Sender<CdpEvent>,
    tasks: Mutex<Vec<JoinHandle<()>>>,
}

impl CdpConnection {
    pub async fn connect(ws_url: &str) -> Result<Self, EngineError> {
        let (ws_stream, _response) = tokio_tungstenite::connect_async(ws_url)
            .await
            .map_err(|e| EngineError::Browser(format!("CDP websocket connect failed: {e}")))?;
        let (mut writer, mut reader) = ws_stream.split();

        let (out_tx, mut out_rx) = mpsc::unbounded_channel::<Message>();
        let pending: Arc<Mutex<PendingMap>> = Arc::new(Mutex::new(HashMap::new()));
        let (events_tx, _) = broadcast::channel::<CdpEvent>(512);

        let writer_task = tokio::spawn(async move {
            while let Some(message) = out_rx.recv().await {
                if writer.send(message).await.is_err() {
                    break;
                }
            }
        });

        let pending_reader = pending.clone();
        let events_reader = events_tx.clone();
        let reader_task = tokio::spawn(async move {
            while let Some(item) = reader.next().await {
                match item {
                    Ok(Message::Text(text)) => {
                        if let Ok(value) = serde_json::from_str::<Value>(text.as_str()) {
                            dispatch(value, &pending_reader, &events_reader).await;
                        }
                    }
                    Ok(Message::Close(_)) => break,
                    Ok(_) => {}
                    Err(_) => break,
                }
            }
            // Connection closed: fail every pending call so callers do not hang.
            let mut map = pending_reader.lock().await;
            for (_, tx) in map.drain() {
                let _ = tx.send(Err(EngineError::Browser("CDP connection closed".into())));
            }
        });

        Ok(Self {
            outgoing: out_tx,
            pending,
            next_id: AtomicU64::new(1),
            events_tx,
            tasks: Mutex::new(vec![writer_task, reader_task]),
        })
    }

    pub fn subscribe(&self) -> broadcast::Receiver<CdpEvent> {
        self.events_tx.subscribe()
    }

    pub async fn send(
        &self,
        method: &str,
        params: Value,
        session_id: Option<&str>,
    ) -> Result<Value, EngineError> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = oneshot::channel();
        self.pending.lock().await.insert(id, tx);

        let mut message = json!({ "id": id, "method": method, "params": params });
        if let Some(sid) = session_id {
            message["sessionId"] = json!(sid);
        }
        let text = message.to_string();
        if self.outgoing.send(Message::Text(text.into())).is_err() {
            self.pending.lock().await.remove(&id);
            return Err(EngineError::Browser("CDP writer is closed".into()));
        }

        match timeout(DEFAULT_CALL_TIMEOUT, rx).await {
            Ok(Ok(result)) => result,
            Ok(Err(_)) => Err(EngineError::Browser("CDP response channel closed".into())),
            Err(_) => {
                self.pending.lock().await.remove(&id);
                Err(EngineError::Timeout(format!(
                    "CDP call '{method}' timed out"
                )))
            }
        }
    }

    pub async fn shutdown(&self) {
        let mut tasks = self.tasks.lock().await;
        for task in tasks.drain(..) {
            task.abort();
        }
    }
}

async fn dispatch(
    value: Value,
    pending: &Arc<Mutex<PendingMap>>,
    events: &broadcast::Sender<CdpEvent>,
) {
    if let Some(id) = value.get("id").and_then(|v| v.as_u64()) {
        let sender = pending.lock().await.remove(&id);
        if let Some(tx) = sender {
            if let Some(error) = value.get("error") {
                let message = error
                    .get("message")
                    .and_then(|m| m.as_str())
                    .unwrap_or("unknown CDP error");
                let _ = tx.send(Err(EngineError::Browser(message.to_string())));
            } else {
                let _ = tx.send(Ok(value.get("result").cloned().unwrap_or(Value::Null)));
            }
        }
    } else if let Some(method) = value.get("method").and_then(|v| v.as_str()) {
        let _ = events.send(CdpEvent {
            method: method.to_string(),
            params: value.get("params").cloned().unwrap_or(Value::Null),
            session_id: value
                .get("sessionId")
                .and_then(|v| v.as_str())
                .map(str::to_string),
        });
    }
}
