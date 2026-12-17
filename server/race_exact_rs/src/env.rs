//! Research switches, read once. Windows' GetEnvironmentVariable dominated a race's run time
//! (dozens of lookups per runner per tick), and live workers never set any `RX_` variable.
use std::{collections::HashMap,env::VarError,sync::OnceLock};

fn all()->&'static HashMap<String,String> {
    static VARS:OnceLock<HashMap<String,String>>=OnceLock::new();
    VARS.get_or_init(||std::env::vars_os().filter_map(|(k,v)|Some((k.into_string().ok()?,v.into_string().ok()?)))
        .filter(|(k,_)|k.starts_with("RX_")).collect())
}
#[inline(always)]
pub fn var(name:&str)->Result<String,VarError> {
    static NONE:OnceLock<bool>=OnceLock::new();
    if *NONE.get_or_init(||all().is_empty()) {Err(VarError::NotPresent)} else {set(name)}
}
#[cold]
#[inline(never)]
fn set(name:&str)->Result<String,VarError> {all().get(name).cloned().ok_or(VarError::NotPresent)}

/// A research switch at this call site, looked up once per process.
#[macro_export]
macro_rules! once_flag {
    ($look:expr) => {{static V:std::sync::OnceLock<bool>=std::sync::OnceLock::new();*V.get_or_init(||$look)}};
}
/// One call site's parameter: (tree root, value), set by the first tree it reads. Another tree
/// at the same site (a second asset file, another course surface) takes the ordinary lookup.
pub type Slot<T>=OnceLock<(usize,T)>;
/// A parameter path plus this call site's own memo.
#[macro_export]
macro_rules! path {
    ($p:literal) => {{static S:$crate::env::Slot<f32>=$crate::env::Slot::new();($p,&S)}};
}
/// `path!` for integer parameters.
#[macro_export]
macro_rules! ipath {
    ($p:literal) => {{static S:$crate::env::Slot<i32>=$crate::env::Slot::new();($p,&S)}};
}
