//! `{data_dir}/browser.sock`: the daemon's way to the browser (TD-5471).
//!
//! A Unix socket only its owner can open, as `cu-agent.sock` is, served on
//! plain threads so it never waits on Tauri's runtime. One JSON request per
//! line, one JSON reply per line; a connection may send several.

use std::io::{self, BufRead, BufReader, Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::Value;

use super::wire::{Refusal, Request, MAX_REQUEST_BYTES, MAX_WAIT_MS};

pub const SOCK_NAME: &str = "browser.sock";

pub fn sock_path(data_dir: &Path) -> PathBuf {
    data_dir.join(SOCK_NAME)
}

pub fn bind(data_dir: &Path) -> io::Result<UnixListener> {
    std::fs::create_dir_all(data_dir)?;
    let path = sock_path(data_dir);
    let _ = std::fs::remove_file(&path);
    let listener = UnixListener::bind(&path)?;
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
    Ok(listener)
}

/// Accept connections until the listener fails, one thread per connection.
pub fn serve<H>(listener: UnixListener, handle: H)
where
    H: Fn(Request) -> Value + Clone + Send + 'static,
{
    for incoming in listener.incoming() {
        match incoming {
            Ok(stream) => {
                let handle = handle.clone();
                let _ = std::thread::Builder::new()
                    .name("browser-client".into())
                    .spawn(move || serve_client(stream, handle));
            }
            Err(e) => {
                log::error!("browser socket ended: {e}");
                return;
            }
        }
    }
}

fn serve_client<H>(stream: UnixStream, handle: H)
where
    H: Fn(Request) -> Value,
{
    // A client idle longer than the longest wait has gone away.
    let _ = stream.set_read_timeout(Some(Duration::from_millis(MAX_WAIT_MS * 2)));
    let Ok(mut writer) = stream.try_clone() else {
        return;
    };
    let mut reader = BufReader::new(stream);
    loop {
        let reply = match read_request(&mut reader) {
            Ok(None) => return,
            Ok(Some(line)) => match Request::parse(&line) {
                Ok(req) => handle(req),
                Err(refusal) => refusal.to_json(),
            },
            Err(refusal) => {
                // The rest of an over-long line cannot be resynchronised.
                let _ = write_reply(&mut writer, &refusal.to_json());
                return;
            }
        };
        if write_reply(&mut writer, &reply).is_err() {
            return;
        }
    }
}

/// The next request line, `None` at end of stream.
fn read_request<R: BufRead>(reader: &mut R) -> Result<Option<String>, Refusal> {
    let mut buf = Vec::new();
    let read = reader
        .by_ref()
        .take(MAX_REQUEST_BYTES as u64 + 1)
        .read_until(b'\n', &mut buf)
        .map_err(|e| Refusal::new("failed", format!("Could not read the request: {e}")))?;
    if read == 0 {
        return Ok(None);
    }
    if buf.len() > MAX_REQUEST_BYTES {
        return Err(Refusal::new("bad_request", "The request is too long."));
    }
    String::from_utf8(buf)
        .map(Some)
        .map_err(|_| Refusal::new("bad_request", "The request is not UTF-8."))
}

fn write_reply<W: Write>(writer: &mut W, reply: &Value) -> io::Result<()> {
    let mut bytes = serde_json::to_vec(reply).map_err(io::Error::other)?;
    bytes.push(b'\n');
    writer.write_all(&bytes)?;
    writer.flush()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::io::{BufRead, BufReader, Write};

    fn short_dir(tag: &str) -> PathBuf {
        // Unix socket paths are capped near 104 bytes on macOS.
        let dir = std::env::temp_dir().join(format!("tstb-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        dir
    }

    fn start(tag: &str) -> PathBuf {
        let dir = short_dir(tag);
        let listener = bind(&dir).unwrap();
        std::thread::spawn(move || {
            serve(listener, |req: Request| match req {
                Request::Status => json!({"ok": true, "tabs": []}),
                other => json!({"ok": true, "tab": other.tab()}),
            })
        });
        sock_path(&dir)
    }

    fn ask(stream: &mut UnixStream, line: &str) -> Value {
        stream.write_all(line.as_bytes()).unwrap();
        let mut reader = BufReader::new(stream.try_clone().unwrap());
        let mut out = String::new();
        reader.read_line(&mut out).unwrap();
        serde_json::from_str(&out).unwrap()
    }

    #[test]
    fn the_socket_is_owner_only_and_answers_line_by_line() {
        let path = start("lines");
        let mode = std::fs::metadata(&path).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
        let mut stream = UnixStream::connect(&path).unwrap();
        assert_eq!(ask(&mut stream, "{\"op\":\"status\"}\n")["ok"], true);
        // The same connection carries the next request.
        let reply = ask(&mut stream, "{\"op\":\"snapshot\",\"tab\":\"s1\"}\n");
        assert_eq!(reply["tab"], "s1");
    }

    #[test]
    fn a_bad_line_gets_a_refusal_and_the_connection_goes_on() {
        let path = start("bad");
        let mut stream = UnixStream::connect(&path).unwrap();
        let reply = ask(
            &mut stream,
            "{\"op\":\"open\",\"tab\":\"s1\",\"url\":\"not an address\"}\n",
        );
        assert_eq!(reply["code"], "bad_request");
        assert_eq!(ask(&mut stream, "{\"op\":\"status\"}\n")["ok"], true);
    }

    #[test]
    fn an_over_long_line_is_refused_unread() {
        let mut reader = BufReader::new(io::Cursor::new(vec![b'a'; MAX_REQUEST_BYTES + 10]));
        assert_eq!(read_request(&mut reader).unwrap_err().code, "bad_request");
        let mut empty = BufReader::new(io::Cursor::new(Vec::new()));
        assert_eq!(read_request(&mut empty).unwrap(), None);
    }
}
