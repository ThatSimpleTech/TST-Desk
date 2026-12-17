//! What the host hears from a tab's page: its loads, new windows, downloads,
//! and the password watcher's word.

use objc2::rc::Retained;
use objc2::runtime::{NSObject, ProtocolObject};
use objc2::{define_class, msg_send, DefinedClass, MainThreadMarker, MainThreadOnly};
use objc2_foundation::{
    NSError, NSHTTPURLResponse, NSObjectProtocol, NSString, NSURLResponse, NSURL,
};
use objc2_web_kit::{
    WKDownload, WKDownloadDelegate, WKNavigation, WKNavigationAction, WKNavigationActionPolicy,
    WKNavigationDelegate, WKNavigationResponse, WKNavigationResponsePolicy, WKScriptMessage,
    WKScriptMessageHandler, WKUIDelegate, WKUserContentController, WKWebView,
    WKWebViewConfiguration, WKWindowFeatures,
};

/// `NSURLErrorCancelled`: a load another load replaced, not a failure.
const CANCELLED: isize = -999;
/// WebKit's "frame load interrupted": the load became a download.
const INTERRUPTED: isize = 102;

pub struct Ivars {
    tab: String,
}

define_class!(
    #[unsafe(super(NSObject))]
    #[thread_kind = MainThreadOnly]
    #[ivars = Ivars]
    pub struct TabDelegate;

    unsafe impl NSObjectProtocol for TabDelegate {}

    unsafe impl WKNavigationDelegate for TabDelegate {
        #[unsafe(method(webView:decidePolicyForNavigationAction:decisionHandler:))]
        fn decide_action(
            &self,
            _web: &WKWebView,
            action: &WKNavigationAction,
            handler: &block2::Block<dyn Fn(WKNavigationActionPolicy)>,
        ) {
            let download = unsafe { action.shouldPerformDownload() };
            handler.call((if download {
                WKNavigationActionPolicy::Download
            } else {
                WKNavigationActionPolicy::Allow
            },));
        }

        #[unsafe(method(webView:decidePolicyForNavigationResponse:decisionHandler:))]
        fn decide_response(
            &self,
            _web: &WKWebView,
            response: &WKNavigationResponse,
            handler: &block2::Block<dyn Fn(WKNavigationResponsePolicy)>,
        ) {
            // What a page cannot show, or a server sends as an attachment, is
            // a download, as in Safari.
            let show = unsafe { response.canShowMIMEType() }
                && !is_attachment(&*unsafe { response.response() });
            handler.call((if show {
                WKNavigationResponsePolicy::Allow
            } else {
                WKNavigationResponsePolicy::Download
            },));
        }

        #[unsafe(method(webView:navigationAction:didBecomeDownload:))]
        fn action_download(
            &self,
            _web: &WKWebView,
            _action: &WKNavigationAction,
            download: &WKDownload,
        ) {
            self.follow(download);
        }

        #[unsafe(method(webView:navigationResponse:didBecomeDownload:))]
        fn response_download(
            &self,
            _web: &WKWebView,
            _response: &WKNavigationResponse,
            download: &WKDownload,
        ) {
            self.follow(download);
        }

        #[unsafe(method(webView:didCommitNavigation:))]
        fn did_commit(&self, _web: &WKWebView, _navigation: Option<&WKNavigation>) {
            super::changed(&self.ivars().tab);
        }

        #[unsafe(method(webView:didFinishNavigation:))]
        fn did_finish(&self, _web: &WKWebView, _navigation: Option<&WKNavigation>) {
            super::load_ended(&self.ivars().tab, Ok(()));
        }

        #[unsafe(method(webView:didFailProvisionalNavigation:withError:))]
        fn did_fail_early(
            &self,
            _web: &WKWebView,
            _navigation: Option<&WKNavigation>,
            error: &NSError,
        ) {
            failed(&self.ivars().tab, error);
        }

        #[unsafe(method(webView:didFailNavigation:withError:))]
        fn did_fail(&self, _web: &WKWebView, _navigation: Option<&WKNavigation>, error: &NSError) {
            failed(&self.ivars().tab, error);
        }

        #[unsafe(method(webViewWebContentProcessDidTerminate:))]
        fn crashed(&self, _web: &WKWebView) {
            super::load_ended(
                &self.ivars().tab,
                Err("The page stopped working. Open it again.".into()),
            );
        }
    }

    unsafe impl WKUIDelegate for TabDelegate {
        #[unsafe(method_id(webView:createWebViewWithConfiguration:forNavigationAction:windowFeatures:))]
        fn new_window(
            &self,
            web: &WKWebView,
            _configuration: &WKWebViewConfiguration,
            action: &WKNavigationAction,
            _features: &WKWindowFeatures,
        ) -> Option<Retained<WKWebView>> {
            // A link or script that opens a new window opens in this tab.
            let request = unsafe { action.request() };
            let _ = unsafe { web.loadRequest(&request) };
            None
        }
    }

    unsafe impl WKScriptMessageHandler for TabDelegate {
        #[unsafe(method(userContentController:didReceiveScriptMessage:))]
        fn message(&self, _controller: &WKUserContentController, message: &WKScriptMessage) {
            // Only the browser's own script world can post this: a page cannot.
            let body = unsafe { message.body() };
            if let Some(host) = body.downcast_ref::<NSString>() {
                super::logins::password_typed(&host.to_string());
            }
        }
    }

    unsafe impl WKDownloadDelegate for TabDelegate {
        #[unsafe(method(download:decideDestinationUsingResponse:suggestedFilename:completionHandler:))]
        fn destination(
            &self,
            download: &WKDownload,
            _response: &NSURLResponse,
            suggested: &NSString,
            handler: &block2::Block<dyn Fn(*mut NSURL)>,
        ) {
            let path = super::downloads::download_path(download, &suggested.to_string());
            let url = NSURL::fileURLWithPath(&NSString::from_str(&path.to_string_lossy()));
            handler.call((Retained::as_ptr(&url) as *mut NSURL,));
        }

        #[unsafe(method(downloadDidFinish:))]
        fn finished(&self, download: &WKDownload) {
            super::downloads::download_ended(download, true);
        }

        #[unsafe(method(download:didFailWithError:resumeData:))]
        fn download_failed(
            &self,
            download: &WKDownload,
            error: &NSError,
            _resume: Option<&objc2_foundation::NSData>,
        ) {
            log::warn!("browser download failed: {}", error.localizedDescription());
            super::downloads::download_ended(download, false);
        }
    }
);

impl TabDelegate {
    pub fn new(mtm: MainThreadMarker, tab: &str) -> Retained<Self> {
        let this = Self::alloc(mtm).set_ivars(Ivars {
            tab: tab.to_string(),
        });
        unsafe { msg_send![super(this), init] }
    }

    fn follow(&self, download: &WKDownload) {
        unsafe { download.setDelegate(Some(ProtocolObject::from_ref(self))) };
        super::downloads::download_started(&self.ivars().tab, download);
    }
}

fn is_attachment(response: &NSURLResponse) -> bool {
    response
        .downcast_ref::<NSHTTPURLResponse>()
        .and_then(|http| http.valueForHTTPHeaderField(&NSString::from_str("Content-Disposition")))
        .is_some_and(|value| {
            value
                .to_string()
                .trim()
                .to_ascii_lowercase()
                .starts_with("attachment")
        })
}

fn failed(tab: &str, error: &NSError) {
    match error.code() {
        CANCELLED => {}
        // The page stays as it was and the file downloads.
        INTERRUPTED => super::load_ended(tab, Ok(())),
        _ => super::load_ended(
            tab,
            Err(format!(
                "The page did not load: {}",
                error.localizedDescription()
            )),
        ),
    }
}
