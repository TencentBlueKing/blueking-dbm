mod thread_running;

use crate::throttle::thread_running::is_thread_running_overloaded;
use crate::{config, db};
use anyhow::{Error, Result};
use std::sync::{Arc, LazyLock};
use std::time::Duration;
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

static THROTTLE: LazyLock<Arc<Semaphore>> = LazyLock::new(|| Arc::new(Semaphore::new(1)));

pub async fn acquire() -> Result<OwnedSemaphorePermit, tokio::sync::AcquireError> {
    THROTTLE.clone().acquire_owned().await
}

pub async fn hold() -> Result<OwnedSemaphorePermit, tokio::sync::AcquireError> {
    THROTTLE.clone().acquire_owned().await
}

pub async fn overload_guard(wp: &db::WrapPool) -> Result<()> {
    loop {
        if is_overloaded(wp).await? {
            let _permit = hold().await?;

            tokio::time::timeout(config::CHECKSUM_CONFIG().throttle.wait_timeout, async {
                loop {
                    if !is_overloaded(wp).await? {
                        break;
                    }
                    tokio::time::sleep(Duration::from_secs(3)).await;
                }
                Ok::<(), Error>(())
            })
            .await??;
        }
        tokio::time::sleep(Duration::from_secs(2)).await
    }
}

async fn is_overloaded(wp: &db::WrapPool) -> Result<bool> {
    tokio::time::timeout(Duration::from_secs(2), async {
        Ok::<bool, Error>(is_thread_running_overloaded(wp).await?)
    })
    .await?
}
