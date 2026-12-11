#import "QuietTestWindows.h"
#import <AppKit/AppKit.h>
#import <objc/runtime.h>

bool FleetQuietTestWindowsEnabled(void) {
    const char *flag = getenv("FLEET_TEST_QUIET_WINDOWS");
    return flag && strcmp(flag, "1") == 0;
}

// Test bundles do not execute FleetApp's main. Install before either entry point
// can construct a window, including panels created by AppKit and WebKit.
static void exchange(Class cls, SEL original, SEL replacement) {
    method_exchangeImplementations(class_getInstanceMethod(cls, original),
                                   class_getInstanceMethod(cls, replacement));
}

static BOOL (*appKitIgnoresMouseEvents)(id, SEL);

bool FleetWindowActuallyIgnoresMouseEvents(NSWindow *window) {
    return appKitIgnoresMouseEvents(window, @selector(ignoresMouseEvents));
}

static char keyRequests;

unsigned long FleetWindowKeyRequests(NSWindow *window) {
    return [objc_getAssociatedObject(window, &keyRequests) unsignedLongValue];
}

static void recordKeyRequest(NSWindow *window) {
    objc_setAssociatedObject(window, &keyRequests, @(FleetWindowKeyRequests(window) + 1),
                             OBJC_ASSOCIATION_RETAIN_NONATOMIC);
}

@implementation NSWindow (FleetQuietTests)

+ (void)load {
    Class cls = NSWindow.class;
    appKitIgnoresMouseEvents = (BOOL (*)(id, SEL))class_getMethodImplementation(cls, @selector(ignoresMouseEvents));
    if (!FleetQuietTestWindowsEnabled()) return;
    exchange(cls, @selector(initWithContentRect:styleMask:backing:defer:),
             @selector(fleet_initWithContentRect:styleMask:backing:defer:));
    exchange(cls, @selector(alphaValue), @selector(fleet_alphaValue));
    exchange(cls, @selector(setAlphaValue:), @selector(fleet_setAlphaValue:));
    exchange(cls, @selector(ignoresMouseEvents), @selector(fleet_ignoresMouseEvents));
    exchange(cls, @selector(setIgnoresMouseEvents:), @selector(fleet_setIgnoresMouseEvents:));
    exchange(cls, @selector(makeKeyAndOrderFront:), @selector(fleet_orderWithoutFocus:));
    exchange(cls, @selector(makeKey), @selector(fleet_ignoreMakeKey));
    exchange(cls, @selector(makeKeyWindow), @selector(fleet_ignoreKeyRequest));
}

- (instancetype)fleet_initWithContentRect:(NSRect)rect styleMask:(NSWindowStyleMask)style
                                  backing:(NSBackingStoreType)backing defer:(BOOL)defer
    __attribute__((objc_method_family(init))) {
    self = [self fleet_initWithContentRect:rect styleMask:style backing:backing defer:defer];
    if (self) {
        [self fleet_setAlphaValue:0]; // Original AppKit setter, before the first order.
        [self fleet_setIgnoresMouseEvents:YES];
        self.excludedFromWindowsMenu = YES;
        self.animationBehavior = NSWindowAnimationBehaviorNone;
        if (NSApp && NSApp.activationPolicy != NSApplicationActivationPolicyProhibited)
            [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
    }
    return self;
}

// Keep the requested animation state available to layout and hit-testing.
// AppKit orders the real window normally, with zero opacity at the compositor.
- (CGFloat)fleet_alphaValue {
    NSNumber *requested = objc_getAssociatedObject(self, @selector(fleet_alphaValue));
    return requested ? requested.doubleValue : 1;
}

- (void)fleet_setAlphaValue:(CGFloat)value {
    objc_setAssociatedObject(self, @selector(fleet_alphaValue), @(value),
                             OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    [self fleet_setAlphaValue:0];
}

- (BOOL)fleet_ignoresMouseEvents {
    NSNumber *requested = objc_getAssociatedObject(self, @selector(fleet_ignoresMouseEvents));
    return requested ? requested.boolValue : NO;
}

- (void)fleet_setIgnoresMouseEvents:(BOOL)ignore {
    objc_setAssociatedObject(self, @selector(fleet_ignoresMouseEvents), @(ignore),
                             OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    [self fleet_setIgnoresMouseEvents:YES];
}

- (void)fleet_orderWithoutFocus:(id)sender { recordKeyRequest(self); [self orderFront:sender]; }
- (void)fleet_ignoreMakeKey { recordKeyRequest(self); }
- (void)fleet_ignoreKeyRequest { recordKeyRequest(self); }
@end

@implementation NSApplication (FleetQuietTests)
+ (void)load {
    if (!FleetQuietTestWindowsEnabled()) return;
    exchange(NSApplication.class, @selector(activate), @selector(fleet_ignoreActivation));
    exchange(NSApplication.class, @selector(activateIgnoringOtherApps:),
             @selector(fleet_ignoreActivationIgnoringOtherApps:));
}
- (void)fleet_ignoreActivation {}
- (void)fleet_ignoreActivationIgnoringOtherApps:(BOOL)ignore {}
@end
