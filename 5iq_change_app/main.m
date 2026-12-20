#import <UIKit/UIKit.h>
#import <WebKit/WebKit.h>

@interface MainVC : UIViewController <WKNavigationDelegate>
@property (nonatomic, strong) WKWebView *web;
@end

@implementation MainVC

- (UIStatusBarStyle)preferredStatusBarStyle {
    return UIStatusBarStyleLightContent;
}

- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = [UIColor colorWithRed:0.043 green:0.055 blue:0.078 alpha:1.0];

    WKWebViewConfiguration *cfg = [[WKWebViewConfiguration alloc] init];
    self.web = [[WKWebView alloc] initWithFrame:self.view.bounds configuration:cfg];
    self.web.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    self.web.opaque = NO;
    self.web.backgroundColor = self.view.backgroundColor;
    self.web.scrollView.backgroundColor = self.view.backgroundColor;
    self.web.navigationDelegate = self;
    [self.view addSubview:self.web];

    [self loadDaemonUI];
}

- (void)loadDaemonUI {
    NSURL *u = [NSURL URLWithString:@"http://127.0.0.1:8300/"];
    [self.web loadRequest:[NSURLRequest requestWithURL:u cachePolicy:NSURLRequestReloadIgnoringLocalCacheData timeoutInterval:5.0]];
}

- (void)webView:(WKWebView *)webView didFailProvisionalNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    NSString *fallback = @"<html><body style='background:#0b0e14;color:#f0f4f8;font-family:-apple-system;display:flex;flex-direction:column;align-items:center;justify-content:center;height:100vh;text-align:center;padding:24px'>"
        "<h2>5iQ Daemon Not Running</h2>"
        "<p style='color:#94a3b8'>Please install <b>com.5iq.iosdaemon</b> in Sileo/Filza and run <b>Userspace Reboot</b> in Dopamine.</p>"
        "<button onclick=\"location.href='http://127.0.0.1:8300/'\" style='background:#f5c542;color:#111;border:none;border-radius:10px;padding:12px 24px;font-weight:800;font-size:15px'>Retry (127.0.0.1:8300)</button>"
        "</body></html>";
    [webView loadHTMLString:fallback baseURL:nil];
}

@end

@interface AppDelegate : UIResponder <UIApplicationDelegate>
@property (nonatomic, strong) UIWindow *window;
@end

@implementation AppDelegate

- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)launchOptions {
    self.window = [[UIWindow alloc] initWithFrame:[UIScreen mainScreen].bounds];
    self.window.rootViewController = [[MainVC alloc] init];
    [self.window makeKeyAndVisible];
    return YES;
}

@end

int main(int argc, char *argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass([AppDelegate class]));
    }
}
