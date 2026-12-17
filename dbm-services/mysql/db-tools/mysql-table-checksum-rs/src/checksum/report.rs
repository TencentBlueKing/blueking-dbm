use std::sync::atomic::AtomicU64;

pub static DONE_COUNT: AtomicU64 = AtomicU64::new(0);
pub static SKIPPED_COUNT: AtomicU64 = AtomicU64::new(0);
