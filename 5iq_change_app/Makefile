THEOS_PACKAGE_SCHEME = rootless
ARCHS = arm64
TARGET := iphone:clang:latest:15.0

include $(THEOS)/makefiles/common.mk

APPLICATION_NAME = 5iQChangeDevice
5iQChangeDevice_FILES = main.m
5iQChangeDevice_CFLAGS = -fobjc-arc -O2
5iQChangeDevice_FRAMEWORKS = UIKit Foundation WebKit

include $(THEOS_MAKE_PATH)/application.mk
