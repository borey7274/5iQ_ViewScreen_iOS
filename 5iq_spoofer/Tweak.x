#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <CoreLocation/CoreLocation.h>
#import <AdSupport/AdSupport.h>
#import <CoreTelephony/CTCarrier.h>
#import <sys/utsname.h>
#import <sys/sysctl.h>
#import <substrate.h>

static NSDictionary *g_profile = nil;
static BOOL g_active = NO;

static void load_5iq_profile(void) {
    NSString *bid = [[NSBundle mainBundle] bundleIdentifier];
    if (!bid || [bid hasPrefix:@"com.apple.springboard"] || [bid hasPrefix:@"com.apple.backboardd"]) {
        g_active = NO;
        return;
    }
    NSArray *paths = @[
        [NSString stringWithFormat:@"/var/jb/var/mobile/5iQ_Spoof/profiles/%@.json", bid],
        [NSString stringWithFormat:@"/var/mobile/5iQ_Spoof/profiles/%@.json", bid],
        @"/var/jb/var/mobile/5iQ_Spoof/active_profile.json",
        @"/var/mobile/5iQ_Spoof/active_profile.json"
    ];
    for (NSString *p in paths) {
        NSData *data = [NSData dataWithContentsOfFile:p];
        if (!data) continue;
        NSDictionary *json = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
        if (![json isKindOfClass:[NSDictionary class]]) continue;
        if (![json[@"enabled"] boolValue]) continue;
        NSString *target = json[@"target_bundle"];
        if (target.length > 0 && [target isEqualToString:bid]) {
            g_profile = json;
            g_active = YES;
            return;
        }
    }
    g_active = NO;
}

// ---- C-level hooks: uname & sysctlbyname ----
static int (*orig_uname)(struct utsname *);
static int hook_uname(struct utsname *name) {
    int ret = orig_uname(name);
    if (ret == 0 && g_active && g_profile) {
        NSString *mach = g_profile[@"hw_machine"];
        if (mach.length > 0) {
            strlcpy(name->machine, [mach UTF8String], sizeof(name->machine));
        }
    }
    return ret;
}

static int (*orig_sysctlbyname)(const char *, void *, size_t *, void *, size_t);
static int hook_sysctlbyname(const char *name, void *oldp, size_t *oldlenp, void *newp, size_t newlen) {
    int ret = orig_sysctlbyname(name, oldp, oldlenp, newp, newlen);
    if (ret == 0 && g_active && g_profile && name && oldp && oldlenp) {
        NSString *val = nil;
        if (strcmp(name, "hw.machine") == 0) val = g_profile[@"hw_machine"];
        else if (strcmp(name, "hw.model") == 0) val = g_profile[@"hw_model"];
        else if (strcmp(name, "kern.osversion") == 0) val = g_profile[@"build_number"];
        if (val.length > 0) {
            const char *cstr = [val UTF8String];
            size_t len = strlen(cstr) + 1;
            if (*oldlenp >= len) {
                memcpy(oldp, cstr, len);
                *oldlenp = len;
            }
        }
    }
    return ret;
}

static CFTypeRef (*orig_MGCopyAnswer)(CFStringRef);
static CFTypeRef hook_MGCopyAnswer(CFStringRef prop) {
    if (g_active && g_profile && prop) {
        NSString *key = (__bridge NSString *)prop;
        NSString *val = nil;
        if ([key isEqualToString:@"ProductType"]) val = g_profile[@"hw_machine"];
        else if ([key isEqualToString:@"HWModelStr"]) val = g_profile[@"hw_model"];
        else if ([key isEqualToString:@"ProductVersion"]) val = g_profile[@"ios_version"];
        else if ([key isEqualToString:@"BuildVersion"]) val = g_profile[@"build_number"];
        else if ([key isEqualToString:@"DeviceName"] || [key isEqualToString:@"UserAssignedDeviceName"]) val = g_profile[@"device_name"];
        else if ([key isEqualToString:@"SerialNumber"]) val = g_profile[@"serial_num"];
        if (val.length > 0) {
            return CFBridgingRetain([val copy]);
        }
    }
    return orig_MGCopyAnswer(prop);
}

// ---- Objective-C hooks ----
%hook UIDevice

- (NSString *)name {
    if (g_active && [g_profile[@"device_name"] length] > 0) {
        return g_profile[@"device_name"];
    }
    return %orig;
}

- (NSString *)systemVersion {
    if (g_active && [g_profile[@"ios_version"] length] > 0) {
        return g_profile[@"ios_version"];
    }
    return %orig;
}

- (NSUUID *)identifierForVendor {
    if (g_active && [g_profile[@"idfv"] length] > 0) {
        NSUUID *u = [[NSUUID alloc] initWithUUIDString:g_profile[@"idfv"]];
        if (u) return u;
    }
    return %orig;
}

%end

%hook ASIdentifierManager

- (NSUUID *)advertisingIdentifier {
    if (g_active && [g_profile[@"idfa"] length] > 0) {
        NSUUID *u = [[NSUUID alloc] initWithUUIDString:g_profile[@"idfa"]];
        if (u) return u;
    }
    return %orig;
}

%end

%hook NSLocale

+ (NSLocale *)currentLocale {
    if (g_active && [g_profile[@"locale"] length] > 0) {
        return [NSLocale localeWithLocaleIdentifier:g_profile[@"locale"]];
    }
    return %orig;
}

+ (NSArray<NSString *> *)preferredLanguages {
    if (g_active && [g_profile[@"locale"] length] > 0) {
        NSString *loc = [g_profile[@"locale"] stringByReplacingOccurrencesOfString:@"_" withString:@"-"];
        return @[loc];
    }
    return %orig;
}

%end

%hook NSTimeZone

+ (NSTimeZone *)systemTimeZone {
    if (g_active && [g_profile[@"timezone"] length] > 0) {
        NSTimeZone *tz = [NSTimeZone timeZoneWithName:g_profile[@"timezone"]];
        if (tz) return tz;
    }
    return %orig;
}

+ (NSTimeZone *)localTimeZone {
    if (g_active && [g_profile[@"timezone"] length] > 0) {
        NSTimeZone *tz = [NSTimeZone timeZoneWithName:g_profile[@"timezone"]];
        if (tz) return tz;
    }
    return %orig;
}

%end

%hook CTCarrier

- (NSString *)carrierName {
    if (g_active && [g_profile[@"carrier"] length] > 0) {
        return g_profile[@"carrier"];
    }
    return %orig;
}

%end

%hook CLLocationManager

- (CLLocation *)location {
    if (g_active && [g_profile[@"location_enabled"] boolValue]) {
        double lat = [g_profile[@"lat"] doubleValue];
        double lon = [g_profile[@"lon"] doubleValue];
        return [[CLLocation alloc] initWithLatitude:lat longitude:lon];
    }
    return %orig;
}

- (void)startUpdatingLocation {
    %orig;
    if (g_active && [g_profile[@"location_enabled"] boolValue] && [self.delegate respondsToSelector:@selector(locationManager:didUpdateLocations:)]) {
        double lat = [g_profile[@"lat"] doubleValue];
        double lon = [g_profile[@"lon"] doubleValue];
        NSString *mode = g_profile[@"location_mode"] ?: @"auto";
        if ([mode isEqualToString:@"walking"]) {
            lat += ((double)(arc4random_uniform(200)) - 100.0) * 0.00001;
            lon += ((double)(arc4random_uniform(200)) - 100.0) * 0.00001;
        } else if ([mode isEqualToString:@"driving"]) {
            lat += ((double)(arc4random_uniform(200)) - 100.0) * 0.0001;
            lon += ((double)(arc4random_uniform(200)) - 100.0) * 0.0001;
        }
        CLLocation *loc = [[CLLocation alloc] initWithLatitude:lat longitude:lon];
        dispatch_async(dispatch_get_main_queue(), ^{
            [self.delegate locationManager:self didUpdateLocations:@[loc]];
        });
    }
}

%end

%ctor {
    @autoreleasepool {
        load_5iq_profile();
        if (g_active) {
            MSHookFunction((void *)uname, (void *)hook_uname, (void **)&orig_uname);
            MSHookFunction((void *)sysctlbyname, (void *)hook_sysctlbyname, (void **)&orig_sysctlbyname);
            void *mgSym = MSFindSymbol(NULL, "_MGCopyAnswer");
            if (mgSym) {
                MSHookFunction(mgSym, (void *)hook_MGCopyAnswer, (void **)&orig_MGCopyAnswer);
            }
            %init;
        }
    }
}
