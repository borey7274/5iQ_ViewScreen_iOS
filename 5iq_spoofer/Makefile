THEOS_PACKAGE_SCHEME = rootless
ARCHS = arm64
TARGET := iphone:clang:latest:15.0

include $(THEOS)/makefiles/common.mk

TWEAK_NAME = 5iQSpoofer
5iQSpoofer_FILES = Tweak.x
5iQSpoofer_CFLAGS = -fobjc-arc -Wno-deprecated-declarations
5iQSpoofer_FRAMEWORKS = UIKit Foundation CoreLocation AdSupport CoreTelephony SystemConfiguration

include $(THEOS_MAKE_PATH)/tweak.mk
