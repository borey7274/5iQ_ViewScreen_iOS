THEOS_PACKAGE_SCHEME = rootless
TARGET := iphone:clang:latest:15.0
ARCHS = arm64

include $(THEOS)/makefiles/common.mk

TOOL_NAME = 5iqdaemon

5iqdaemon_FILES = main.m
5iqdaemon_CFLAGS = -fobjc-arc -O2 -Wno-deprecated-declarations
5iqdaemon_FRAMEWORKS = Foundation UIKit CoreGraphics ImageIO IOSurface IOKit
5iqdaemon_PRIVATE_FRAMEWORKS = BackBoardServices GraphicsServices MobileCoreServices
5iqdaemon_CODESIGN_FLAGS = -Sentitlements.plist
5iqdaemon_INSTALL_PATH = /var/jb/usr/bin

include $(THEOS_MAKE_PATH)/tool.mk
