use std::sync::LazyLock;
use tokio_util::sync::CancellationToken;
static CANCEL_TOKEN: LazyLock<CancellationToken> = LazyLock::new(CancellationToken::new);

pub fn cancel_token() -> &'static CancellationToken {
    &CANCEL_TOKEN
}
