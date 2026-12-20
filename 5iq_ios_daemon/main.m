// 5iQ iOS Helper Daemon (Dopamine Rootless arm64)
// Port 8200: HTTP JSON API (IOHIDEvent Touch/Key + Local 200-Slot Container Swapper)
// Port 9200: Raw MJPEG Stream (IOSurface / CARenderServer -> JPEG 30-60 FPS)

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <CoreGraphics/CoreGraphics.h>
#import <ImageIO/ImageIO.h>
#import <arpa/inet.h>
#import <netinet/in.h>
#import <netinet/tcp.h>
#import <sys/socket.h>
#import <sys/wait.h>
#import <spawn.h>
#import <dlfcn.h>
#import <mach/mach_time.h>
#import <signal.h>
#import <unistd.h>

extern char **environ;

static void run_sh(const char *cmd) {
    if (!cmd || !*cmd) return;
    const char *sh = (access("/var/jb/bin/sh", X_OK) == 0) ? "/var/jb/bin/sh" : "/bin/sh";
    pid_t pid = 0;
    const char *argv[] = { sh, "-c", cmd, NULL };
    if (posix_spawn(&pid, sh, NULL, NULL, (char *const *)argv, environ) == 0 && pid > 0) {
        int st = 0;
        waitpid(pid, &st, 0);
    }
}

// ---- Private CoreGraphics / QuartzCore / IOKit / BackBoard declarations (dynamically resolved) ----
typedef struct __IOHIDEvent *IOHIDEventRef;
typedef struct __IOHIDEventSystemClient *IOHIDEventSystemClientRef;

static IOHIDEventSystemClientRef (*pIOHIDEventSystemClientCreate)(CFAllocatorRef) = NULL;
static void (*pIOHIDEventSystemClientDispatchEvent)(IOHIDEventSystemClientRef, IOHIDEventRef) = NULL;
static IOHIDEventRef (*pIOHIDEventCreateDigitizerFingerEvent)(
    CFAllocatorRef, uint64_t, uint32_t, uint32_t,
    uint32_t, CGFloat, CGFloat, CGFloat, CGFloat,
    CGFloat, Boolean, Boolean, uint32_t) = NULL;
static IOHIDEventRef (*pIOHIDEventCreateKeyboardEvent)(
    CFAllocatorRef, uint64_t, uint16_t, uint16_t, Boolean, uint32_t) = NULL;
static void (*pIOHIDEventSetIntegerValue)(IOHIDEventRef, uint32_t, int32_t) = NULL;
typedef struct __IOSurface *IOSurfaceRef;
static IOSurfaceRef (*pIOSurfaceCreate)(CFDictionaryRef) = NULL;
static kern_return_t (*pIOSurfaceLock)(IOSurfaceRef, uint32_t, uint32_t *) = NULL;
static kern_return_t (*pIOSurfaceUnlock)(IOSurfaceRef, uint32_t, uint32_t *) = NULL;
static void *(*pIOSurfaceGetBaseAddress)(IOSurfaceRef) = NULL;
static size_t (*pIOSurfaceGetBytesPerRow)(IOSurfaceRef) = NULL;
static void (*pCARenderServerRenderDisplay)(kern_return_t, CFStringRef, IOSurfaceRef, int, int) = NULL;

@interface UIScreen (Priv)
- (CGFloat)_scale;
@end

@interface NSObject (LSPriv)
+ (instancetype)defaultWorkspace;
- (BOOL)openApplicationWithBundleID:(NSString *)bundleID;
@end

static IOHIDEventSystemClientRef g_hidClient = NULL;
static CGFloat g_screenW = 375.0;
static CGFloat g_screenH = 667.0;
static CGFloat g_scale = 2.0;

static volatile int g_fps = 35;
static volatile CGFloat g_jpegQuality = 0.45;
static volatile CGFloat g_streamScale = 0.5;

static void (*pBKSHIDEventSetDigitizerInfo)(IOHIDEventRef, uint32_t, uint8_t, uint8_t, CFStringRef, CFTimeInterval, float) = NULL;

static void init_hid(void) {
    void *iokit = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_LAZY);
    if (iokit) {
        pIOHIDEventSystemClientCreate = dlsym(iokit, "IOHIDEventSystemClientCreate");
        pIOHIDEventSystemClientDispatchEvent = dlsym(iokit, "IOHIDEventSystemClientDispatchEvent");
        pIOHIDEventCreateDigitizerFingerEvent = dlsym(iokit, "IOHIDEventCreateDigitizerFingerEvent");
        pIOHIDEventCreateKeyboardEvent = dlsym(iokit, "IOHIDEventCreateKeyboardEvent");
        pIOHIDEventSetIntegerValue = dlsym(iokit, "IOHIDEventSetIntegerValue");
    }
    void *qc = dlopen("/System/Library/Frameworks/QuartzCore.framework/QuartzCore", RTLD_LAZY);
    if (qc) {
        pCARenderServerRenderDisplay = dlsym(qc, "CARenderServerRenderDisplay");
    }
    void *iosurf = dlopen("/System/Library/Frameworks/IOSurface.framework/IOSurface", RTLD_LAZY);
    if (iosurf) {
        pIOSurfaceCreate = dlsym(iosurf, "IOSurfaceCreate");
        pIOSurfaceLock = dlsym(iosurf, "IOSurfaceLock");
        pIOSurfaceUnlock = dlsym(iosurf, "IOSurfaceUnlock");
        pIOSurfaceGetBaseAddress = dlsym(iosurf, "IOSurfaceGetBaseAddress");
        pIOSurfaceGetBytesPerRow = dlsym(iosurf, "IOSurfaceGetBytesPerRow");
    }
    dlopen("/System/Library/Frameworks/CoreServices.framework/CoreServices", RTLD_LAZY);
    if (pIOHIDEventSystemClientCreate) {
        g_hidClient = pIOHIDEventSystemClientCreate(kCFAllocatorDefault);
    }
    void *bbs = dlopen("/System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices", RTLD_LAZY);
    if (bbs) {
        pBKSHIDEventSetDigitizerInfo = dlsym(bbs, "BKSHIDEventSetDigitizerInfo");
    }
    CGRect bounds = [[UIScreen mainScreen] bounds];
    if (bounds.size.width > 0 && bounds.size.height > 0) {
        g_screenW = bounds.size.width;
        g_screenH = bounds.size.height;
    }
    CGFloat sc = [[UIScreen mainScreen] scale];
    if (sc > 0) g_scale = sc;
}

static void send_touch_event(CGFloat px, CGFloat py, int phase) {
    // phase: 0=down, 1=move, 2=up
    if (!g_hidClient || !pIOHIDEventCreateDigitizerFingerEvent || !pIOHIDEventSystemClientDispatchEvent) return;
    CGFloat nx = MAX(0.0, MIN(1.0, px / g_screenW));
    CGFloat ny = MAX(0.0, MIN(1.0, py / g_screenH));
    uint64_t ts = mach_absolute_time();
    uint32_t mask = (phase == 1) ? 4 : 3; // Position vs Range|Touch
    Boolean touch = (phase != 2);
    IOHIDEventRef ev = pIOHIDEventCreateDigitizerFingerEvent(
        kCFAllocatorDefault, ts, 0, 2, mask, nx, ny, 0.0,
        touch ? 1.0 : 0.0, 0.0, touch, touch, 0
    );
    if (ev) {
        if (pIOHIDEventSetIntegerValue) pIOHIDEventSetIntegerValue(ev, 0xB0014, 1); // IsBuiltIn
        if (pBKSHIDEventSetDigitizerInfo) {
            pBKSHIDEventSetDigitizerInfo(ev, 0, 0, 0, NULL, 0, 0);
        }
        pIOHIDEventSystemClientDispatchEvent(g_hidClient, ev);
        CFRelease(ev);
    }
}

static void send_key_event(uint16_t page, uint16_t usage) {
    if (!g_hidClient || !pIOHIDEventCreateKeyboardEvent || !pIOHIDEventSystemClientDispatchEvent) return;
    uint64_t ts = mach_absolute_time();
    IOHIDEventRef down = pIOHIDEventCreateKeyboardEvent(kCFAllocatorDefault, ts, page, usage, true, 0);
    if (down) { pIOHIDEventSystemClientDispatchEvent(g_hidClient, down); CFRelease(down); }
    usleep(30000);
    IOHIDEventRef up = pIOHIDEventCreateKeyboardEvent(kCFAllocatorDefault, mach_absolute_time(), page, usage, false, 0);
    if (up) { pIOHIDEventSystemClientDispatchEvent(g_hidClient, up); CFRelease(up); }
}

// ---- Fast IOSurface Screen Capture -> JPEG ----
static NSData *capture_screen_jpeg(void) {
    if (!pIOSurfaceCreate || !pIOSurfaceLock || !pIOSurfaceUnlock || !pIOSurfaceGetBaseAddress || !pIOSurfaceGetBytesPerRow) return nil;
    int w = (int)(g_screenW * g_scale * g_streamScale);
    int h = (int)(g_screenH * g_scale * g_streamScale);
    if (w < 100) w = 375;
    if (h < 100) h = 667;
    int bpr = ((w * 4) + 63) & ~63;
    NSDictionary *props = @{
        @"IOSurfaceWidth": @(w),
        @"IOSurfaceHeight": @(h),
        @"IOSurfaceBytesPerElement": @4,
        @"IOSurfaceBytesPerRow": @(bpr),
        @"IOSurfacePixelFormat": @(0x42475241) // 'BGRA'
    };
    IOSurfaceRef surf = pIOSurfaceCreate((__bridge CFDictionaryRef)props);
    if (!surf) return nil;

    if (pCARenderServerRenderDisplay) {
        pCARenderServerRenderDisplay(0, CFSTR("LCD"), surf, 0, 0);
    }
    pIOSurfaceLock(surf, 1, NULL); // kIOSurfaceLockReadOnly = 1
    void *base = pIOSurfaceGetBaseAddress(surf);
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(
        base, w, h, 8, pIOSurfaceGetBytesPerRow(surf), cs,
        kCGBitmapByteOrder32Little | kCGImageAlphaPremultipliedFirst
    );
    CGImageRef cgImg = ctx ? CGBitmapContextCreateImage(ctx) : NULL;
    if (ctx) CGContextRelease(ctx);
    CGColorSpaceRelease(cs);
    pIOSurfaceUnlock(surf, 1, NULL);
    CFRelease(surf);
    if (!cgImg) return nil;

    NSMutableData *jpg = [NSMutableData data];
    CGImageDestinationRef dest = CGImageDestinationCreateWithData(
        (__bridge CFMutableDataRef)jpg, CFSTR("public.jpeg"), 1, NULL
    );
    if (dest) {
        NSDictionary *opts = @{(id)kCGImageDestinationLossyCompressionQuality: @(g_jpegQuality)};
        CGImageDestinationAddImage(dest, cgImg, (__bridge CFDictionaryRef)opts);
        CGImageDestinationFinalize(dest);
        CFRelease(dest);
    }
    CGImageRelease(cgImg);
    return jpg;
}

// ---- Local 200-Slot Container Swapper (<1s on device) ----
static NSString *find_data_container(NSString *bundleId) {
    NSFileManager *fm = [NSFileManager defaultManager];
    NSString *root = @"/var/mobile/Containers/Data/Application";
    NSArray *dirs = [fm contentsOfDirectoryAtPath:root error:nil];
    for (NSString *d in dirs) {
        NSString *full = [root stringByAppendingPathComponent:d];
        NSString *meta = [full stringByAppendingPathComponent:@".com.apple.mobile_container_manager.metadata.plist"];
        NSDictionary *plist = [NSDictionary dictionaryWithContentsOfFile:meta];
        if ([plist[@"MCMMetadataIdentifier"] isEqualToString:bundleId]) {
            return full;
        }
    }
    return nil;
}

static void kill_app_by_bundle(NSString *bundleId) {
    // Simple terminate via pkill -f or killall fallback
    NSString *cmd = [NSString stringWithFormat:@"/var/jb/usr/bin/pkill -9 -f '%@' 2>/dev/null || pkill -9 -f '%@' 2>/dev/null", bundleId, bundleId];
    run_sh(cmd.UTF8String);
}

static void write_spoof_profile(NSDictionary *profile) {
    if (!profile || profile.count == 0) return;
    NSData *data = [NSJSONSerialization dataWithJSONObject:profile options:0 error:nil];
    if (!data) return;
    NSFileManager *fm = [NSFileManager defaultManager];
    NSArray *dirs = @[@"/var/mobile/5iQ_Spoof", @"/var/jb/var/mobile/5iQ_Spoof"];
    for (NSString *dir in dirs) {
        [fm createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:@{NSFilePosixPermissions: @0755} error:nil];
        NSString *p = [dir stringByAppendingPathComponent:@"active_profile.json"];
        [data writeToFile:p atomically:YES];
        [fm setAttributes:@{NSFilePosixPermissions: @0644} ofItemAtPath:p error:nil];
    }
}

static NSDictionary *swap_container_ex(NSString *bundleId, int prevSlot, int targetSlot, BOOL launch, BOOL wipeTarget, BOOL kcReset, NSDictionary *profile) {
    NSFileManager *fm = [NSFileManager defaultManager];
    write_spoof_profile(profile);
    NSString *dataDir = find_data_container(bundleId);
    if (!dataDir) {
        return @{@"ok": @NO, @"error": @"App container not found"};
    }
    kill_app_by_bundle(bundleId);

    NSString *base = [NSString stringWithFormat:@"/var/mobile/5iQ_Containers/%@", bundleId];
    [fm createDirectoryAtPath:base withIntermediateDirectories:YES attributes:nil error:nil];

    NSArray *subfolders = @[@"Documents", @"Library", @"tmp"];
    if (prevSlot > 0 && prevSlot != targetSlot) {
        NSString *prevDir = [NSString stringWithFormat:@"%@/slot_%d", base, prevSlot];
        [fm removeItemAtPath:prevDir error:nil];
        [fm createDirectoryAtPath:prevDir withIntermediateDirectories:YES attributes:nil error:nil];
        for (NSString *sub in subfolders) {
            NSString *src = [dataDir stringByAppendingPathComponent:sub];
            NSString *dst = [prevDir stringByAppendingPathComponent:sub];
            if ([fm fileExistsAtPath:src]) {
                [fm copyItemAtPath:src toPath:dst error:nil];
            }
        }
    }

    for (NSString *sub in subfolders) {
        NSString *dst = [dataDir stringByAppendingPathComponent:sub];
        [fm removeItemAtPath:dst error:nil];
    }

    NSString *targDir = [NSString stringWithFormat:@"%@/slot_%d", base, targetSlot];
    if (wipeTarget) {
        [fm removeItemAtPath:targDir error:nil];
    }
    if (kcReset) {
        NSString *appTag = [[bundleId componentsSeparatedByString:@"."] lastObject] ?: bundleId;
        NSString *kcCmd = [NSString stringWithFormat:
            @"PATH=/var/jb/usr/bin:/usr/bin:/bin:$PATH; "
            @"if command -v sqlite3 >/dev/null 2>&1 && [ -f /var/Keychains/keychain-2.db ]; then "
            @"sqlite3 /var/Keychains/keychain-2.db \"DELETE FROM genp WHERE agrp LIKE '%%%@%%' OR agrp LIKE '%%%@%%'; DELETE FROM inet WHERE agrp LIKE '%%%@%%'; DELETE FROM cert WHERE agrp LIKE '%%%@%%'; DELETE FROM keys WHERE agrp LIKE '%%%@%%';\" 2>/dev/null; fi",
            bundleId, appTag, bundleId, bundleId, bundleId];
        run_sh(kcCmd.UTF8String);
    }

    NSString *detail = @"SWAPPED_FRESH";
    if ([fm fileExistsAtPath:targDir]) {
        for (NSString *sub in subfolders) {
            NSString *src = [targDir stringByAppendingPathComponent:sub];
            NSString *dst = [dataDir stringByAppendingPathComponent:sub];
            if ([fm fileExistsAtPath:src]) {
                [fm copyItemAtPath:src toPath:dst error:nil];
            } else {
                [fm createDirectoryAtPath:dst withIntermediateDirectories:YES attributes:nil error:nil];
            }
        }
        detail = @"SWAPPED_EXISTING";
    } else {
        for (NSString *sub in subfolders) {
            [fm createDirectoryAtPath:[dataDir stringByAppendingPathComponent:sub] withIntermediateDirectories:YES attributes:nil error:nil];
        }
    }

    NSString *chownCmd = [NSString stringWithFormat:@"chown -R 501:501 '%@/Documents' '%@/Library' '%@/tmp' 2>/dev/null", dataDir, dataDir, dataDir];
    run_sh(chownCmd.UTF8String);

    BOOL launched = NO;
    if (launch) {
        Class cls = NSClassFromString(@"LSApplicationWorkspace");
        id ws = cls ? [cls defaultWorkspace] : nil;
        if (ws && [ws respondsToSelector:@selector(openApplicationWithBundleID:)]) {
            launched = [ws openApplicationWithBundleID:bundleId];
        }
    }
    return @{@"ok": @YES, @"detail": detail, @"launched": @(launched)};
}

static NSDictionary *swap_container_local(NSString *bundleId, int prevSlot, int targetSlot, BOOL launch) {
    return swap_container_ex(bundleId, prevSlot, targetSlot, launch, NO, NO, nil);
}

// ---- TCP Server Helpers ----
static int create_listen_socket(int port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    int yes = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = INADDR_ANY;
    addr.sin_port = htons(port);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) return -1;
    if (listen(fd, 128) < 0) return -1;
    return fd;
}

static void run_mjpeg_server(void) {
    int srv = create_listen_socket(9200);
    if (srv < 0) return;
    while (1) {
        int cli = accept(srv, NULL, NULL);
        if (cli < 0) continue;
        dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_HIGH, 0), ^{
            int one = 1;
            setsockopt(cli, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
            char req[1024];
            recv(cli, req, sizeof(req), 0);
            const char *hdr = "HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=frame\r\nCache-Control: no-store\r\n\r\n";
            if (send(cli, hdr, strlen(hdr), 0) <= 0) { close(cli); return; }
            while (1) {
                @autoreleasepool {
                    NSTimeInterval t0 = CFAbsoluteTimeGetCurrent();
                    NSData *jpg = capture_screen_jpeg();
                    if (jpg && jpg.length > 0) {
                        char partHdr[128];
                        int n = snprintf(partHdr, sizeof(partHdr), "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %lu\r\n\r\n", (unsigned long)jpg.length);
                        if (send(cli, partHdr, n, 0) <= 0) break;
                        if (send(cli, jpg.bytes, jpg.length, 0) <= 0) break;
                        if (send(cli, "\r\n", 2, 0) <= 0) break;
                    }
                    NSTimeInterval dt = CFAbsoluteTimeGetCurrent() - t0;
                    NSTimeInterval target = 1.0 / MAX(10, MIN(60, g_fps));
                    if (dt < target) usleep((useconds_t)((target - dt) * 1000000));
                }
            }
            close(cli);
        });
    }
}

static void send_json(int cli, int code, NSDictionary *obj) {
    NSData *body = [NSJSONSerialization dataWithJSONObject:obj options:0 error:nil] ?: [NSData data];
    char hdr[256];
    int n = snprintf(hdr, sizeof(hdr),
        "HTTP/1.1 %d OK\r\nContent-Type: application/json\r\nContent-Length: %lu\r\nConnection: close\r\n\r\n",
        code, (unsigned long)body.length);
    send(cli, hdr, n, 0);
    if (body.length > 0) send(cli, body.bytes, body.length, 0);
}

static void handle_http_client(int cli) {
    @autoreleasepool {
        char buf[32768];
        ssize_t n = recv(cli, buf, sizeof(buf) - 1, 0);
        if (n <= 0) { close(cli); return; }
        buf[n] = '\0';
        NSString *raw = [NSString stringWithUTF8String:buf];
        NSRange hdrEnd = [raw rangeOfString:@"\r\n\r\n"];
        NSString *head = hdrEnd.location != NSNotFound ? [raw substringToIndex:hdrEnd.location] : raw;
        NSString *bodyStr = hdrEnd.location != NSNotFound ? [raw substringFromIndex:hdrEnd.location + 4] : @"";

        NSArray *lines = [head componentsSeparatedByString:@"\r\n"];
        NSArray *reqLine = [lines.firstObject componentsSeparatedByString:@" "];
        if (reqLine.count < 2) { close(cli); return; }
        NSString *method = reqLine[0];
        NSString *path = reqLine[1];

        NSDictionary *jsonBody = @{};
        if ([method isEqualToString:@"POST"] && bodyStr.length > 0) {
            id parsed = [NSJSONSerialization JSONObjectWithData:[bodyStr dataUsingEncoding:NSUTF8StringEncoding] options:0 error:nil];
            if ([parsed isKindOfClass:[NSDictionary class]]) jsonBody = parsed;
        }

        if ([path isEqualToString:@"/status"]) {
            send_json(cli, 200, @{
                @"daemon": @"5iq",
                @"version": @"1.0.0",
                @"arch": @"arm64",
                @"width": @(g_screenW),
                @"height": @(g_screenH),
                @"ready": @YES
            });
        } else if ([path isEqualToString:@"/touch"]) {
            CGFloat x = [jsonBody[@"x"] doubleValue];
            CGFloat y = [jsonBody[@"y"] doubleValue];
            NSString *act = jsonBody[@"a"] ?: @"tap";
            if ([act isEqualToString:@"down"]) send_touch_event(x, y, 0);
            else if ([act isEqualToString:@"move"]) send_touch_event(x, y, 1);
            else if ([act isEqualToString:@"up"]) send_touch_event(x, y, 2);
            else {
                send_touch_event(x, y, 0);
                usleep(12000);
                send_touch_event(x, y, 2);
            }
            send_json(cli, 200, @{@"ok": @YES});
        } else if ([path isEqualToString:@"/swipe"]) {
            CGFloat x1 = [jsonBody[@"fromX"] doubleValue], y1 = [jsonBody[@"fromY"] doubleValue];
            CGFloat x2 = [jsonBody[@"toX"] doubleValue], y2 = [jsonBody[@"toY"] doubleValue];
            int steps = 10;
            send_touch_event(x1, y1, 0);
            for (int i = 1; i <= steps; i++) {
                usleep(8000);
                CGFloat t = (CGFloat)i / steps;
                send_touch_event(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, 1);
            }
            send_touch_event(x2, y2, 2);
            send_json(cli, 200, @{@"ok": @YES});
        } else if ([path isEqualToString:@"/key"]) {
            NSString *name = jsonBody[@"name"] ?: @"home";
            if ([name isEqualToString:@"home"]) send_key_event(0x0C, 0x40); // Consumer Menu/Home
            else if ([name isEqualToString:@"lock"]) send_key_event(0x0C, 0x30); // Power
            send_json(cli, 200, @{@"ok": @YES});
        } else if ([path isEqualToString:@"/containers/switch"]) {
            NSString *bid = jsonBody[@"bundleId"] ?: @"";
            int prev = [jsonBody[@"prevSlot"] intValue];
            int targ = [jsonBody[@"targetSlot"] intValue];
            BOOL launch = jsonBody[@"launch"] ? [jsonBody[@"launch"] boolValue] : YES;
            send_json(cli, 200, swap_container_local(bid, prev, targ, launch));
        } else if ([path isEqualToString:@"/containers/rrs"]) {
            NSString *bid = jsonBody[@"bundleId"] ?: @"";
            int prev = [jsonBody[@"prevSlot"] intValue];
            int targ = [jsonBody[@"targetSlot"] intValue];
            BOOL launch = jsonBody[@"launch"] ? [jsonBody[@"launch"] boolValue] : YES;
            BOOL wipe = [jsonBody[@"wipeTarget"] boolValue];
            BOOL kc = [jsonBody[@"keychainReset"] boolValue];
            NSDictionary *prof = [jsonBody[@"profile"] isKindOfClass:[NSDictionary class]] ? jsonBody[@"profile"] : nil;
            send_json(cli, 200, swap_container_ex(bid, prev, targ, launch, wipe, kc, prof));
        } else if ([path isEqualToString:@"/containers/clear"]) {
            NSString *bid = jsonBody[@"bundleId"] ?: @"";
            int slot = [jsonBody[@"slot"] intValue];
            NSString *targDir = [NSString stringWithFormat:@"/var/mobile/5iQ_Containers/%@/slot_%d", bid, slot];
            [[NSFileManager defaultManager] removeItemAtPath:targDir error:nil];
            send_json(cli, 200, @{@"ok": @YES});
        } else if ([path isEqualToString:@"/launch"]) {
            NSString *bid = jsonBody[@"bundleId"] ?: @"";
            BOOL ok = NO;
            Class cls = NSClassFromString(@"LSApplicationWorkspace");
            id ws = cls ? [cls defaultWorkspace] : nil;
            if (bid.length > 0 && ws && [ws respondsToSelector:@selector(openApplicationWithBundleID:)]) {
                ok = [ws openApplicationWithBundleID:bid];
            }
            send_json(cli, 200, @{@"ok": @(ok)});
        } else {
            send_json(cli, 404, @{@"ok": @NO, @"error": @"Not found"});
        }
        close(cli);
    }
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    @autoreleasepool {
        init_hid();
        dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_HIGH, 0), ^{
            run_mjpeg_server();
        });
        int srv = create_listen_socket(8200);
        if (srv < 0) return 1;
        while (1) {
            int cli = accept(srv, NULL, NULL);
            if (cli < 0) continue;
            dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0), ^{
                handle_http_client(cli);
            });
        }
    }
    return 0;
}
