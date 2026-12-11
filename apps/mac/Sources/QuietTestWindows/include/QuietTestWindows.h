#include <stdbool.h>

bool FleetQuietTestWindowsEnabled(void);

#ifdef __OBJC__
@class NSWindow;
// Read AppKit's value even when quiet tests expose the caller's requested value.
bool FleetWindowActuallyIgnoresMouseEvents(NSWindow * _Nonnull window);
unsigned long FleetWindowKeyRequests(NSWindow * _Nonnull window);
#endif
