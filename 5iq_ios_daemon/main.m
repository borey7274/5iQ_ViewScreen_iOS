// 5iQ iOS Helper Daemon (Dopamine Rootless arm64)
// Port 8200: HTTP JSON API (IOHIDEvent Touch/Key + Local 200-Slot Container Swapper)
// Port 9200: Raw MJPEG Stream (IOSurface / CARenderServer -> JPEG 30-60 FPS)

#import <Foundation/Foundation.h>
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
    void *mg = dlopen("/usr/lib/libMobileGestalt.dylib", RTLD_LAZY);
    if (mg) {
        CFTypeRef (*pMGCopy)(CFStringRef) = dlsym(mg, "MGCopyAnswer");
        if (pMGCopy) {
            NSNumber *mw = CFBridgingRelease(pMGCopy(CFSTR("main-screen-width")));
            NSNumber *mh = CFBridgingRelease(pMGCopy(CFSTR("main-screen-height")));
            NSNumber *ms = CFBridgingRelease(pMGCopy(CFSTR("main-screen-scale")));
            CGFloat sc = [ms doubleValue] > 0 ? [ms doubleValue] : 2.0;
            g_scale = sc;
            if ([mw doubleValue] > 0 && [mh doubleValue] > 0) {
                g_screenW = [mw doubleValue] / sc;
                g_screenH = [mh doubleValue] / sc;
            }
        }
    }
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
    NSString *bid = [profile[@"target_bundle"] isKindOfClass:[NSString class]] ? profile[@"target_bundle"] : @"";
    NSArray *dirs = @[@"/var/mobile/5iQ_Spoof", @"/var/jb/var/mobile/5iQ_Spoof"];
    for (NSString *dir in dirs) {
        [fm createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:@{NSFilePosixPermissions: @0755} error:nil];
        NSString *p = [dir stringByAppendingPathComponent:@"active_profile.json"];
        [data writeToFile:p atomically:YES];
        [fm setAttributes:@{NSFilePosixPermissions: @0644} ofItemAtPath:p error:nil];
        if (bid.length > 0) {
            NSString *pdir = [dir stringByAppendingPathComponent:@"profiles"];
            [fm createDirectoryAtPath:pdir withIntermediateDirectories:YES attributes:@{NSFilePosixPermissions: @0755} error:nil];
            NSString *bp = [pdir stringByAppendingPathComponent:[NSString stringWithFormat:@"%@.json", bid]];
            [data writeToFile:bp atomically:YES];
            [fm setAttributes:@{NSFilePosixPermissions: @0644} ofItemAtPath:bp error:nil];
        }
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

static void send_html(int cli, NSString *html) {
    NSData *body = [html dataUsingEncoding:NSUTF8StringEncoding] ?: [NSData data];
    char hdr[256];
    int n = snprintf(hdr, sizeof(hdr),
        "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: %lu\r\nConnection: close\r\n\r\n",
        (unsigned long)body.length);
    send(cli, hdr, n, 0);
    if (body.length > 0) send(cli, body.bytes, body.length, 0);
}

static NSLock *g_dbLock = nil;
static NSString *const kSlotsDbPath = @"/var/mobile/5iQ_Spoof/slots_db.json";

static NSMutableDictionary *load_slots_db(void) {
    if (!g_dbLock) g_dbLock = [[NSLock alloc] init];
    [g_dbLock lock];
    NSMutableDictionary *db = nil;
    NSData *d = [NSData dataWithContentsOfFile:kSlotsDbPath];
    if (d) {
        id obj = [NSJSONSerialization JSONObjectWithData:d options:NSJSONReadingMutableContainers error:nil];
        if ([obj isKindOfClass:[NSMutableDictionary class]]) db = obj;
    }
    if (!db) db = [NSMutableDictionary dictionary];
    [g_dbLock unlock];
    return db;
}

static void save_slots_db(NSDictionary *db) {
    if (!g_dbLock) g_dbLock = [[NSLock alloc] init];
    [g_dbLock lock];
    [[NSFileManager defaultManager] createDirectoryAtPath:@"/var/mobile/5iQ_Spoof" withIntermediateDirectories:YES attributes:nil error:nil];
    NSData *d = [NSJSONSerialization dataWithJSONObject:db options:0 error:nil];
    if (d) [d writeToFile:kSlotsDbPath atomically:YES];
    [g_dbLock unlock];
}

static NSDictionary *generate_device_profile(NSString *bundleId, NSString *locPreset, NSString *spoofMode, NSString *fixedModel, NSString *fixedIos) {
    NSArray *models = @[
        @{@"name": @"iPhone 6s", @"machine": @"iPhone8,1", @"board": @"N71AP"},
        @{@"name": @"iPhone 7", @"machine": @"iPhone9,1", @"board": @"D10AP"},
        @{@"name": @"iPhone 8", @"machine": @"iPhone10,1", @"board": @"D20AP"},
        @{@"name": @"iPhone X (GSM)", @"machine": @"iPhone10,6", @"board": @"D221AP"},
        @{@"name": @"iPhone XR", @"machine": @"iPhone11,8", @"board": @"N841AP"},
        @{@"name": @"iPhone XS Max", @"machine": @"iPhone11,6", @"board": @"D331pAP"},
        @{@"name": @"iPhone 11", @"machine": @"iPhone12,1", @"board": @"N104AP"},
        @{@"name": @"iPhone 11 Pro Max", @"machine": @"iPhone12,5", @"board": @"D431AP"},
        @{@"name": @"iPhone 12", @"machine": @"iPhone13,2", @"board": @"D53gAP"},
        @{@"name": @"iPhone 12 Pro Max", @"machine": @"iPhone13,4", @"board": @"D54pAP"},
        @{@"name": @"iPhone 13", @"machine": @"iPhone14,5", @"board": @"D17AP"},
        @{@"name": @"iPhone 13 Pro Max", @"machine": @"iPhone14,3", @"board": @"D64AP"},
        @{@"name": @"iPhone 14", @"machine": @"iPhone14,7", @"board": @"D27AP"},
        @{@"name": @"iPhone 14 Pro Max", @"machine": @"iPhone15,3", @"board": @"D74AP"},
        @{@"name": @"iPhone 15", @"machine": @"iPhone15,4", @"board": @"D37AP"},
        @{@"name": @"iPhone 15 Pro Max", @"machine": @"iPhone16,2", @"board": @"D84AP"},
        @{@"name": @"iPhone 16", @"machine": @"iPhone17,3", @"board": @"D47AP"},
        @{@"name": @"iPhone 16 Pro Max", @"machine": @"iPhone17,2", @"board": @"D94AP"},
        @{@"name": @"iPhone 17 Pro Max", @"machine": @"iPhone18,2", @"board": @"D95AP"}
    ];
    NSArray *iosVers = @[
        @[@"16.3", @"20D47"], @[@"16.7.2", @"20H115"],
        @[@"17.4.2", @"21E236"], @[@"17.6.1", @"21G93"],
        @[@"18.4.1", @"22E252"], @[@"18.7.2", @"22H124"],
        @[@"26.1.2", @"23B101"]
    ];
    NSDictionary *locs = @{
        @"vn": @{@"lat": @21.0285, @"lon": @105.8542, @"cc": @"VN", @"tz": @"Asia/Ho_Chi_Minh", @"loc": @"vi_VN", @"car": @"Viettel"},
        @"us": @{@"lat": @40.7128, @"lon": @-74.0060, @"cc": @"US", @"tz": @"America/New_York", @"loc": @"en_US", @"car": @"T-Mobile"},
        @"de": @{@"lat": @51.3397, @"lon": @12.3731, @"cc": @"DE", @"tz": @"Europe/Berlin", @"loc": @"de_DE", @"car": @"O2 DE"},
        @"kr": @{@"lat": @37.5665, @"lon": @126.9780, @"cc": @"KR", @"tz": @"Asia/Seoul", @"loc": @"ko_KR", @"car": @"SK Telecom"},
        @"jp": @{@"lat": @35.6762, @"lon": @139.6503, @"cc": @"JP", @"tz": @"Asia/Tokyo", @"loc": @"ja_JP", @"car": @"Docomo"}
    };
    NSDictionary *m = models[arc4random_uniform((uint32_t)models.count)];
    NSArray *iv = iosVers[arc4random_uniform((uint32_t)iosVers.count)];
    if ([spoofMode isEqualToString:@"select"]) {
        if (fixedModel.length > 0) {
            for (NSDictionary *cand in models) {
                if ([cand[@"name"] isEqualToString:fixedModel]) { m = cand; break; }
            }
        }
        if (fixedIos.length > 0) {
            for (NSArray *cand in iosVers) {
                if ([cand[0] isEqualToString:fixedIos]) { iv = cand; break; }
            }
        }
    }
    NSString *lk = locPreset ?: @"us";
    if ([lk isEqualToString:@"random"] || [lk isEqualToString:@"auto"]) {
        NSArray *keys = locs.allKeys;
        lk = keys[arc4random_uniform((uint32_t)keys.count)];
    }
    NSDictionary *loc = locs[lk] ?: locs[@"us"];
    BOOL locOn = ![locPreset isEqualToString:@"off"];
    return @{
        @"enabled": @YES,
        @"target_bundle": bundleId ?: @"",
        @"model_name": m[@"name"],
        @"hw_machine": m[@"machine"],
        @"hw_model": m[@"board"],
        @"ios_version": iv[0],
        @"build_number": iv[1],
        @"device_name": [NSString stringWithFormat:@"iPhone-%u", 1000 + arc4random_uniform(9000)],
        @"idfv": [[[NSUUID UUID] UUIDString] uppercaseString],
        @"idfa": [[[NSUUID UUID] UUIDString] uppercaseString],
        @"carrier": loc[@"car"],
        @"locale": loc[@"loc"],
        @"timezone": loc[@"tz"],
        @"location_enabled": @(locOn),
        @"location_mode": @"auto",
        @"lat": loc[@"lat"],
        @"lon": loc[@"lon"],
        @"countryCode": loc[@"cc"]
    };
}

static NSString *ondevice_rrs_html(void) {
    return @"<!DOCTYPE html><html><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover'>"
    "<meta name='apple-mobile-web-app-capable' content='yes'>"
    "<meta name='apple-mobile-web-app-title' content='5iQ ChangeDevice'>"
    "<title>5iQ Change Device (On-Phone)</title>"
    "<style>*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}body{margin:0;background:#0b0e14;color:#f0f4f8;font-family:-apple-system,sans-serif;height:100dvh;display:flex;flex-direction:column}"
    ".top{padding:10px;background:#131822;border-bottom:1px solid #293244;display:flex;flex-direction:column;gap:8px}"
    ".apps{display:flex;gap:6px;overflow-x:auto}.app{flex:0 0 auto;background:#1b2230;color:#94a3b8;border:1px solid #293244;border-radius:8px;padding:6px 10px;font-size:12px;font-weight:700}"
    ".app.act{background:#f5c542;color:#111;border-color:#f5c542}"
    ".row{display:flex;gap:8px;align-items:center}select,input{background:#1b2230;color:#fff;border:1px solid #293244;border-radius:8px;padding:7px 9px;font-size:12.5px}"
    ".rst{flex:1;background:linear-gradient(135deg,#ea580c,#f97316);color:#fff;border:none;border-radius:10px;padding:10px;font-weight:800;font-size:13px}"
    ".res{flex:1;background:linear-gradient(135deg,#1d4ed8,#3b82f6);color:#fff;border:none;border-radius:10px;padding:10px;font-weight:800;font-size:13px}"
    ".grid{flex:1;overflow-y:auto;padding:8px;display:grid;grid-template-columns:repeat(8,1fr);gap:5px;align-content:start}"
    ".s{aspect-ratio:1/1;background:#1e2533;border:1.5px solid #334155;border-radius:8px;display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:700;position:relative}"
    ".s.saved{background:#163628;border-color:#2ecc71;color:#86efac}.s.act{background:#1d4ed8;border-color:#f5c542;color:#fff}.s.sel{outline:2px solid #fff}"
    ".bot{padding:10px;background:#131822;border-top:1px solid #293244;display:flex;flex-direction:column;gap:6px}"
    ".btn{background:#1b2230;color:#fff;border:1px solid #293244;border-radius:8px;padding:8px;font-weight:700;font-size:12px;flex:1}"
    "</style></head><body>"
    "<div class='top'><div class='row'><b>📱 5iQ Change Device</b><span style='flex:1'></span>"
    "<select id='smode' onchange='toggleSel()'><option value='random'>🎲 Random</option><option value='select'>🎯 Select</option></select>"
    "<select id='loc'><option value='auto'>📍 Auto</option><option value='vn'>🇻🇳 VN</option><option value='us'>🇺🇸 US</option><option value='de'>🇩🇪 DE</option><option value='kr'>🇰🇷 KR</option><option value='jp'>🇯🇵 JP</option><option value='off'>🚫 Real</option></select></div>"
    "<div id='selbox' class='row' style='display:none'>"
    "<select id='fmod' style='flex:1'><option>iPhone 6s</option><option>iPhone 7</option><option>iPhone 8</option><option>iPhone X (GSM)</option><option>iPhone XR</option><option>iPhone XS Max</option><option>iPhone 11</option><option>iPhone 11 Pro Max</option><option>iPhone 12</option><option>iPhone 12 Pro Max</option><option>iPhone 13</option><option>iPhone 13 Pro Max</option><option>iPhone 14</option><option>iPhone 14 Pro Max</option><option>iPhone 15</option><option selected>iPhone 15 Pro Max</option><option>iPhone 16</option><option>iPhone 16 Pro Max</option><option>iPhone 17 Pro Max</option></select>"
    "<select id='fios'><option>16.3</option><option>16.7.2</option><option>17.4.2</option><option>17.6.1</option><option selected>18.4.1</option><option>18.7.2</option><option>26.1.2</option></select></div>"
    "<div class='apps' id='apps'></div>"
    "<div class='row'><button class='rst' onclick='doRRS(true)'>⚡ RESET (New)</button><button class='res' onclick='doRRS(false)'>▶ RESTORE</button></div></div>"
    "<div class='grid' id='grid'></div>"
    "<div class='bot'><div class='row'><span id='info' style='font-size:12px;font-weight:700'>Slot #1</span><span id='prof' style='font-size:11px;color:#93c5fd;margin-left:auto'></span></div>"
    "<div class='row'><input id='lbl' placeholder='Label / Note...' style='flex:1'><button class='btn' style='flex:0 0 70px;background:#f5c542;color:#111' onclick='saveLbl()'>💾 Save</button><button class='btn' style='flex:0 0 60px;background:#3b181c;color:#fca5a5' onclick='clr()'>🗑</button></div>"
    "<div id='st' style='font-size:11px;color:#94a3b8'>Ready (On-Device Mode)</div></div>"
    "<script>"
    "const APPS=[{id:'com.facebook.Facebook',n:'📘 FB'},{id:'com.facebook.Messenger',n:'💬 Msg'},{id:'com.toyopagroup.picaboo',n:'👻 Snap'},{id:'com.burbn.instagram',n:'📸 IG'},{id:'com.zhiliaoapp.musically',n:'🎵 TikTok'},{id:'com.zhiliaoapp.musically.c2',n:'🧬 TikTok 2'},{id:'com.google.chrome.ios',n:'🌐 Chrome'},{id:'com.finalwire.aida64',n:'🔧 AIDA64'}];"
    "let bid=APPS[0].id, sel=1, prev=0, data={};"
    "function toggleSel(){document.getElementById('selbox').style.display=document.getElementById('smode').value==='select'?'flex':'none';}"
    "async function api(u,b){const r=await fetch(u,b?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}:{});return r.json();}"
    "async function load(){data=await api('/containers/state?bundleId='+encodeURIComponent(bid));prev=data.active_slot||0;render();}"
    "function render(){const ae=document.getElementById('apps');ae.innerHTML='';for(const a of APPS){const b=document.createElement('button');b.className='app'+(a.id===bid?' act':'');b.textContent=a.n;b.onclick=()=>{bid=a.id;load();};ae.appendChild(b);}"
    "const g=document.getElementById('grid');g.innerHTML='';const sl=data.slots||{};"
    "for(let i=1;i<=200;i++){const s=sl[String(i)]||{};const d=document.createElement('div');d.className='s'+(i===prev?' act':(s.status==='saved'||s.exists?' saved':''))+(i===sel?' sel':'');d.textContent=i;d.onclick=()=>{sel=i;render();};g.appendChild(d);}"
    "const cur=sl[String(sel)]||{};document.getElementById('info').textContent='Slot #'+sel+(sel===prev?' • ACTIVE':'');document.getElementById('lbl').value=cur.label||'';"
    "const p=cur.profile||{};document.getElementById('prof').textContent=p.model_name?(p.model_name+' iOS '+p.ios_version+' '+(p.countryCode||'')):'Empty';}"
    "async function doRRS(wipe){document.getElementById('st').textContent=(wipe?'Resetting':'Restoring')+' Slot #'+sel+'...';"
    "const r=await api('/containers/rrs',{bundleId:bid,prevSlot:prev,targetSlot:sel,launch:true,wipeTarget:wipe,keychainReset:wipe,locPreset:document.getElementById('loc').value,spoofMode:document.getElementById('smode').value,fixedModel:document.getElementById('fmod').value,fixedIos:document.getElementById('fios').value});"
    "document.getElementById('st').textContent=(r.ok?'Done: '+(r.profile?.model_name||'')+' '+(r.detail||''):r.error);await load();}"
    "async function saveLbl(){await api('/containers/meta',{bundleId:bid,slot:sel,label:document.getElementById('lbl').value});document.getElementById('st').textContent='Saved #'+sel;await load();}"
    "async function clr(){await api('/containers/clear',{bundleId:bid,slot:sel});document.getElementById('st').textContent='Cleared #'+sel;await load();}"
    "load();"
    "</script></body></html>";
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

        if ([path isEqualToString:@"/"] || [path isEqualToString:@"/ui"]) {
            send_html(cli, ondevice_rrs_html());
        } else if ([path isEqualToString:@"/status"]) {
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
        } else if ([path hasPrefix:@"/containers/state"]) {
            NSString *bid = @"com.facebook.Facebook";
            NSRange qr = [path rangeOfString:@"bundleId="];
            if (qr.location != NSNotFound) {
                bid = [[path substringFromIndex:qr.location + qr.length] stringByRemovingPercentEncoding] ?: bid;
            }
            NSMutableDictionary *db = load_slots_db();
            NSMutableDictionary *appEntry = [db[bid] isKindOfClass:[NSDictionary class]] ? [db[bid] mutableCopy] : [NSMutableDictionary dictionary];
            NSMutableDictionary *slots = [appEntry[@"slots"] isKindOfClass:[NSDictionary class]] ? [appEntry[@"slots"] mutableCopy] : [NSMutableDictionary dictionary];
            NSFileManager *fm = [NSFileManager defaultManager];
            NSString *base = [NSString stringWithFormat:@"/var/mobile/5iQ_Containers/%@", bid];
            for (int i = 1; i <= 200; i++) {
                NSString *k = [NSString stringWithFormat:@"%d", i];
                NSString *sd = [NSString stringWithFormat:@"%@/slot_%d", base, i];
                if ([fm fileExistsAtPath:sd]) {
                    NSMutableDictionary *cur = [slots[k] isKindOfClass:[NSDictionary class]] ? [slots[k] mutableCopy] : [NSMutableDictionary dictionary];
                    cur[@"exists"] = @YES;
                    if (!cur[@"status"]) cur[@"status"] = @"saved";
                    slots[k] = cur;
                }
            }
            send_json(cli, 200, @{@"ok": @YES, @"bundleId": bid, @"active_slot": appEntry[@"active_slot"] ?: @0, @"slots": slots});
        } else if ([path isEqualToString:@"/containers/meta"]) {
            NSString *bid = jsonBody[@"bundleId"] ?: @"com.facebook.Facebook";
            int slot = MAX(1, MIN(200, [jsonBody[@"slot"] intValue]));
            NSMutableDictionary *db = load_slots_db();
            NSMutableDictionary *appEntry = [db[bid] isKindOfClass:[NSDictionary class]] ? [db[bid] mutableCopy] : [NSMutableDictionary dictionary];
            NSMutableDictionary *slots = [appEntry[@"slots"] isKindOfClass:[NSDictionary class]] ? [appEntry[@"slots"] mutableCopy] : [NSMutableDictionary dictionary];
            NSString *k = [NSString stringWithFormat:@"%d", slot];
            NSMutableDictionary *cur = [slots[k] isKindOfClass:[NSDictionary class]] ? [slots[k] mutableCopy] : [NSMutableDictionary dictionary];
            if (jsonBody[@"label"]) cur[@"label"] = jsonBody[@"label"];
            if (jsonBody[@"note"]) cur[@"note"] = jsonBody[@"note"];
            if (!cur[@"status"]) cur[@"status"] = @"saved";
            slots[k] = cur;
            appEntry[@"slots"] = slots;
            db[bid] = appEntry;
            save_slots_db(db);
            send_json(cli, 200, @{@"ok": @YES});
        } else if ([path isEqualToString:@"/containers/rrs"]) {
            NSString *bid = jsonBody[@"bundleId"] ?: @"";
            int prev = [jsonBody[@"prevSlot"] intValue];
            int targ = MAX(1, MIN(200, [jsonBody[@"targetSlot"] intValue]));
            BOOL launch = jsonBody[@"launch"] ? [jsonBody[@"launch"] boolValue] : YES;
            BOOL wipe = [jsonBody[@"wipeTarget"] boolValue];
            BOOL kc = [jsonBody[@"keychainReset"] boolValue];
            NSDictionary *prof = [jsonBody[@"profile"] isKindOfClass:[NSDictionary class]] ? jsonBody[@"profile"] : nil;
            NSMutableDictionary *db = load_slots_db();
            NSMutableDictionary *appEntry = [db[bid] isKindOfClass:[NSDictionary class]] ? [db[bid] mutableCopy] : [NSMutableDictionary dictionary];
            NSMutableDictionary *slots = [appEntry[@"slots"] isKindOfClass:[NSDictionary class]] ? [appEntry[@"slots"] mutableCopy] : [NSMutableDictionary dictionary];
            NSString *tk = [NSString stringWithFormat:@"%d", targ];
            NSMutableDictionary *tSlot = [slots[tk] isKindOfClass:[NSDictionary class]] ? [slots[tk] mutableCopy] : [NSMutableDictionary dictionary];
            if (!prof) {
                if (!wipe && [tSlot[@"profile"] isKindOfClass:[NSDictionary class]]) {
                    prof = tSlot[@"profile"];
                } else {
                    prof = generate_device_profile(bid, jsonBody[@"locPreset"] ?: @"auto", jsonBody[@"spoofMode"] ?: @"random", jsonBody[@"fixedModel"] ?: @"", jsonBody[@"fixedIos"] ?: @"");
                }
            }
            NSMutableDictionary *res = [swap_container_ex(bid, prev, targ, launch, wipe, kc, prof) mutableCopy];
            if ([res[@"ok"] boolValue]) {
                if (prev > 0 && prev != targ) {
                    NSString *pk = [NSString stringWithFormat:@"%d", prev];
                    NSMutableDictionary *pSlot = [slots[pk] isKindOfClass:[NSDictionary class]] ? [slots[pk] mutableCopy] : [NSMutableDictionary dictionary];
                    pSlot[@"status"] = @"saved";
                    slots[pk] = pSlot;
                }
                tSlot[@"status"] = @"active";
                tSlot[@"profile"] = prof;
                slots[tk] = tSlot;
                appEntry[@"active_slot"] = @(targ);
                appEntry[@"slots"] = slots;
                db[bid] = appEntry;
                save_slots_db(db);
                res[@"profile"] = prof;
            }
            send_json(cli, 200, res);
        } else if ([path isEqualToString:@"/containers/clear"]) {
            NSString *bid = jsonBody[@"bundleId"] ?: @"";
            int slot = [jsonBody[@"slot"] intValue];
            NSString *targDir = [NSString stringWithFormat:@"/var/mobile/5iQ_Containers/%@/slot_%d", bid, slot];
            [[NSFileManager defaultManager] removeItemAtPath:targDir error:nil];
            NSMutableDictionary *db = load_slots_db();
            NSMutableDictionary *appEntry = [db[bid] isKindOfClass:[NSDictionary class]] ? [db[bid] mutableCopy] : [NSMutableDictionary dictionary];
            NSMutableDictionary *slots = [appEntry[@"slots"] isKindOfClass:[NSDictionary class]] ? [appEntry[@"slots"] mutableCopy] : [NSMutableDictionary dictionary];
            [slots removeObjectForKey:[NSString stringWithFormat:@"%d", slot]];
            appEntry[@"slots"] = slots;
            db[bid] = appEntry;
            save_slots_db(db);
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
        int srv = create_listen_socket(8300);
        if (srv < 0) srv = create_listen_socket(8200);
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
