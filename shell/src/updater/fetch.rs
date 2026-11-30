//! GitHub fetch for the updater.
//!
//! Two requests, and nothing else: the releases list, then the asset
//! named by that list. No client id, no query beyond `per_page`.

use std::path::Path;

use futures_util::StreamExt;
use tokio::io::AsyncWriteExt;

use super::plan::{
    initial_download_allowed, parse_releases, redirect_allowed, releases_api_allowed, releases_url,
    sha256_hex, Release, MAX_DOWNLOAD_BYTES, MAX_SUMS_BYTES,
};

pub fn client() -> Result<reqwest::Client, String> {
    // TD-5424: the OS certificate store (a reqwest feature), plus
    // network.ca_file and network.proxy from config.yaml.
    let settings = super::network::load(&crate::daemon::data_dir());
    let builder = super::network::apply(reqwest::Client::builder(), &settings)?;
    builder
        .user_agent("TST-Desk-updater/0.1 (release check)")
        .connect_timeout(std::time::Duration::from_secs(15))
        .timeout(std::time::Duration::from_secs(15 * 60))
        .redirect(reqwest::redirect::Policy::custom(|attempt| {
            if attempt.previous().len() >= 5 {
                return attempt.error("too many redirects");
            }
            if redirect_allowed(attempt.url()) {
                attempt.follow()
            } else {
                let to = format!(
                    "{}://{}",
                    attempt.url().scheme(),
                    attempt.url().host_str().unwrap_or("")
                );
                attempt.error(format!("redirect refused: {to}"))
            }
        }))
        .build()
        .map_err(|e| format!("client build failed: {e}"))
}

/// reqwest's Display stops at "error following redirect for url (...)" or
/// "error sending request for url (...)"; the reason (which host was
/// refused, a refused connection, a DNS or certificate failure) is in the
/// source chain.
fn with_causes(e: &reqwest::Error) -> String {
    let mut text = e.to_string();
    let mut source = std::error::Error::source(e);
    while let Some(cause) = source {
        let cause_text = cause.to_string();
        if !text.contains(&cause_text) {
            text.push_str(": ");
            text.push_str(&cause_text);
        }
        source = cause.source();
    }
    text
}

/// The update check could not get an answer from GitHub (TD-5229). Says
/// what kind of failure it was in words, then the full cause chain, so the
/// message alone tells a dropped network from a refused or intercepted one.
pub(crate) fn unreachable_message(e: &reqwest::Error) -> String {
    let what = if e.is_timeout() {
        "GitHub did not answer in time"
    } else if e.is_connect() {
        "Could not connect to GitHub"
    } else {
        "The request to GitHub failed"
    };
    format!(
        "{what}, so the update check stopped. Check the network connection and try again. \
         Details: {}",
        with_causes(e)
    )
}

pub async fn fetch_releases(http: &reqwest::Client) -> Result<Vec<Release>, String> {
    let url = releases_url();
    if !releases_api_allowed(&url) {
        return Err("the releases URL is not the GitHub API for this repo".into());
    }
    let response = http
        .get(&url)
        .header("Accept", "application/vnd.github+json")
        .send()
        .await
        .map_err(|e| unreachable_message(&e))?;
    if response.status() == reqwest::StatusCode::FORBIDDEN
        || response.status() == reqwest::StatusCode::TOO_MANY_REQUESTS
    {
        return Err("GitHub rate-limited the update check. Try again later.".into());
    }
    let response = response
        .error_for_status()
        .map_err(|e| format!("GitHub returned an error: {e}"))?;
    let body = response
        .text()
        .await
        .map_err(|e| format!("release read failed: {}", with_causes(&e)))?;
    if body.len() > MAX_SUMS_BYTES * 5 {
        return Err("the release list was larger than expected".into());
    }
    parse_releases(&body)
}

pub async fn download_text(http: &reqwest::Client, url: &str) -> Result<String, String> {
    if !initial_download_allowed(url) {
        return Err("refused a download URL that is not this repo's release".into());
    }
    let response = send_download(http, url).await?;
    let body = response
        .text()
        .await
        .map_err(|e| format!("checksum read failed: {}", with_causes(&e)))?;
    if body.len() > MAX_SUMS_BYTES {
        return Err("SHA256SUMS.txt was larger than expected".into());
    }
    Ok(body)
}

pub async fn download_verified(
    http: &reqwest::Client,
    url: &str,
    dest: &Path,
    expected_sha256: &str,
    mut on_progress: impl FnMut(u64, Option<u64>),
) -> Result<(), String> {
    if !initial_download_allowed(url) {
        return Err("refused a download URL that is not this repo's release".into());
    }
    let response = send_download(http, url).await?;
    let total = response.content_length();
    if total.is_some_and(|n| n > MAX_DOWNLOAD_BYTES) {
        return Err("the release asset is larger than this updater will download".into());
    }
    if let Some(parent) = dest.parent() {
        tokio::fs::create_dir_all(parent)
            .await
            .map_err(|e| format!("could not create the update directory: {e}"))?;
    }
    let partial = dest.with_file_name(format!(
        "{}.partial",
        dest.file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("download")
    ));
    let mut file = tokio::fs::File::create(&partial)
        .await
        .map_err(|e| format!("could not write the download: {e}"))?;
    let mut got: u64 = 0;
    let mut stream = response.bytes_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|e| format!("download failed: {}", with_causes(&e)))?;
        got += chunk.len() as u64;
        if got > MAX_DOWNLOAD_BYTES {
            let _ = tokio::fs::remove_file(&partial).await;
            return Err("the release asset is larger than this updater will download".into());
        }
        file.write_all(&chunk)
            .await
            .map_err(|e| format!("could not write the download: {e}"))?;
        on_progress(got, total);
    }
    file.flush()
        .await
        .map_err(|e| format!("could not finish the download: {e}"))?;
    drop(file);
    let bytes = tokio::fs::read(&partial)
        .await
        .map_err(|e| format!("could not read the download back: {e}"))?;
    if sha256_hex(&bytes) != expected_sha256.to_ascii_lowercase() {
        let _ = tokio::fs::remove_file(&partial).await;
        return Err(super::plan::checksum_failed_detail().into());
    }
    tokio::fs::rename(&partial, dest)
        .await
        .map_err(|e| format!("could not save the download: {e}"))?;
    Ok(())
}

async fn send_download(http: &reqwest::Client, url: &str) -> Result<reqwest::Response, String> {
    let response = http
        .get(url)
        .send()
        .await
        .map_err(|e| format!("download failed: {}", with_causes(&e)))?;
    response
        .error_for_status()
        .map_err(|e| format!("download failed: {}", with_causes(&e)))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A refused connection on loopback: no outside network, and the real
    /// reqwest error type the check sees when the network is down.
    #[tokio::test]
    async fn an_unreachable_check_says_why() {
        let http = client().expect("client");
        let err = http
            .get("http://127.0.0.1:1/releases")
            .send()
            .await
            .expect_err("nothing listens on port 1");
        let text = unreachable_message(&err);
        assert!(text.starts_with("Could not connect to GitHub"), "{text}");
        assert!(text.contains("Check the network connection"), "{text}");
        // The OS reason survives, which "error sending request" alone lost.
        assert!(text.to_lowercase().contains("refused"), "{text}");
    }
}
