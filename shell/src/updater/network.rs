//! The updater behind an organisation's proxy (TD-5424, ENTERPRISE-01).
//!
//! The updater trusted only the certificates compiled into it, so behind a
//! TLS-inspecting proxy every check failed with `UnknownIssuer`. reqwest now
//! loads the OS certificate store as well (`rustls-tls-native-roots`), and
//! this reads the two `network:` keys the daemon reads from `config.yaml`:
//! `ca_file`, a PEM bundle to trust too, and `proxy`. With `proxy` unset,
//! reqwest takes `HTTPS_PROXY`/`HTTP_PROXY` from the environment (not the
//! macOS or Windows system proxy: that needs a feature this build leaves off).

use std::path::{Path, PathBuf};

#[derive(Debug, Default, PartialEq, Eq)]
pub struct NetworkSettings {
    pub ca_file: Option<PathBuf>,
    pub proxy: Option<String>,
}

/// The `network:` section of a `config.yaml`'s text; empty when absent or unreadable.
pub fn from_yaml(text: &str) -> NetworkSettings {
    let Ok(root) = serde_yml::from_str::<serde_yml::Value>(text) else {
        return NetworkSettings::default();
    };
    let Some(section) = root.get("network").and_then(serde_yml::Value::as_mapping) else {
        return NetworkSettings::default();
    };
    let text_of = |key: &str| {
        section
            .get(key)
            .and_then(serde_yml::Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
    };
    NetworkSettings {
        ca_file: text_of("ca_file").map(|text| expand_home(&text)),
        proxy: text_of("proxy"),
    }
}

/// `~` as the daemon expands it, so one `ca_file` works for both (review
/// of TD-5424: the updater read `~/corp.pem` literally).
fn expand_home(text: &str) -> PathBuf {
    let rest = if text == "~" {
        Some("")
    } else {
        text.strip_prefix("~/").or_else(|| text.strip_prefix("~\\"))
    };
    match (rest, dirs::home_dir()) {
        (Some(rest), Some(home)) => home.join(rest),
        _ => PathBuf::from(text),
    }
}

pub fn load(data_dir: &Path) -> NetworkSettings {
    let own = std::fs::read_to_string(data_dir.join("config.yaml"))
        .map(|text| from_yaml(&text))
        .unwrap_or_default();
    pinned(own, &super::managed::read().network)
}

/// *own* with the machine policy's `network` pins over it (TD-5419), as the
/// daemon applies them over config.yaml. `None` pins a key to none.
pub fn pinned(
    mut own: NetworkSettings,
    pins: &std::collections::BTreeMap<String, Option<String>>,
) -> NetworkSettings {
    if let Some(ca_file) = pins.get("ca_file") {
        own.ca_file = ca_file.as_deref().map(expand_home);
    }
    if let Some(proxy) = pins.get("proxy") {
        own.proxy = proxy.clone();
    }
    own
}

/// Apply *settings* to a client being built. A CA file that cannot be read
/// is an error the check shows, not one skipped in silence.
pub fn apply(
    mut builder: reqwest::ClientBuilder,
    settings: &NetworkSettings,
) -> Result<reqwest::ClientBuilder, String> {
    if let Some(path) = &settings.ca_file {
        let pem = std::fs::read(path)
            .map_err(|e| format!("network.ca_file {} could not be read: {e}", path.display()))?;
        let certs = reqwest::Certificate::from_pem_bundle(&pem).map_err(|e| {
            format!(
                "network.ca_file {} is not a PEM bundle: {e}",
                path.display()
            )
        })?;
        // A DER file or other text parses to no certificates at all: say so
        // rather than trust nothing extra in silence (review of TD-5424).
        if certs.is_empty() {
            return Err(format!(
                "network.ca_file {} holds no PEM certificates",
                path.display()
            ));
        }
        for cert in certs {
            builder = builder.add_root_certificate(cert);
        }
    }
    if let Some(proxy) = &settings.proxy {
        let proxy = reqwest::Proxy::all(proxy)
            .map_err(|e| format!("network.proxy is not a proxy URL: {e}"))?;
        builder = builder.proxy(proxy);
    }
    Ok(builder)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_two_keys_and_nothing_else() {
        let text = "presets: {}\nnetwork:\n  ca_file: /etc/corp/root.pem\n  proxy: http://proxy.corp:8080\n";
        assert_eq!(
            from_yaml(text),
            NetworkSettings {
                ca_file: Some(PathBuf::from("/etc/corp/root.pem")),
                proxy: Some("http://proxy.corp:8080".into()),
            }
        );
        assert_eq!(from_yaml("presets: {}\n"), NetworkSettings::default());
        assert_eq!(
            from_yaml("network:\n  proxy: \"\"\n"),
            NetworkSettings::default()
        );
        assert_eq!(from_yaml(":: not yaml"), NetworkSettings::default());
    }

    #[test]
    fn a_ca_file_under_home_is_expanded_like_the_daemon() {
        let home = dirs::home_dir().expect("a home directory");
        let settings = from_yaml("network:\n  ca_file: ~/corp/root.pem\n");
        assert_eq!(settings.ca_file, Some(home.join("corp/root.pem")));
        let plain = from_yaml("network:\n  ca_file: /etc/corp/root.pem\n");
        assert_eq!(plain.ca_file, Some(PathBuf::from("/etc/corp/root.pem")));
    }

    #[test]
    fn a_ca_file_that_cannot_be_read_says_so() {
        let settings = NetworkSettings {
            ca_file: Some(PathBuf::from("/nonexistent/root.pem")),
            proxy: None,
        };
        let err = apply(reqwest::Client::builder(), &settings)
            .err()
            .unwrap_or_default();
        assert!(
            err.contains("network.ca_file /nonexistent/root.pem could not be read"),
            "{err}"
        );
    }

    #[test]
    fn a_ca_file_with_no_pem_certificates_says_so() {
        let dir = std::env::temp_dir().join(format!("tst-ca-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let path = dir.join("root.der");
        let _ = std::fs::write(&path, [0x30u8, 0x82, 0x01, 0x0a]);
        let settings = NetworkSettings {
            ca_file: Some(path.clone()),
            proxy: None,
        };
        let err = apply(reqwest::Client::builder(), &settings)
            .err()
            .unwrap_or_default();
        let _ = std::fs::remove_dir_all(&dir);
        assert!(err.contains("holds no PEM certificates"), "{err}");
    }

    #[test]
    fn a_bad_proxy_says_so_and_a_good_one_builds() {
        let bad = NetworkSettings {
            ca_file: None,
            proxy: Some("::".into()),
        };
        assert!(apply(reqwest::Client::builder(), &bad).is_err());
        let good = NetworkSettings {
            ca_file: None,
            proxy: Some("http://proxy.corp:8080".into()),
        };
        assert!(apply(reqwest::Client::builder(), &good)
            .and_then(|b| b.build().map_err(|e| e.to_string()))
            .is_ok());
    }

    #[test]
    fn a_policy_pin_wins_over_config_yaml() {
        let own = NetworkSettings {
            ca_file: Some(PathBuf::from("/home/me/mine.pem")),
            proxy: Some("http://mine.example:3128".into()),
        };
        let mut pins = std::collections::BTreeMap::new();
        pins.insert(
            "proxy".to_string(),
            Some("http://corp.example:8080".to_string()),
        );
        pins.insert("ca_file".to_string(), None);
        let merged = pinned(own, &pins);
        assert_eq!(merged.proxy.as_deref(), Some("http://corp.example:8080"));
        assert_eq!(merged.ca_file, None, "pinned to none");
        let unpinned = pinned(NetworkSettings::default(), &Default::default());
        assert_eq!(unpinned, NetworkSettings::default());
    }
}
