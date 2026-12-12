//! Only an explicit global opt-in lets project tools install dependencies.
use vis_extension::{CallContext, Error};

pub async fn can_sync(cx: &CallContext) -> Result<bool, Error> {
    cx.setting_or("sync_dependencies", false).await
}
