"""The macOS menu-bar icon: click for a popover with today's savings.

A left click opens a popover showing the local page /siftctx/popover (tokens
saved today, an hourly chart, the tools that saved most); a right click opens
a small menu. Needs PyObjC with WebKit, which the `tray` extra installs on
macOS. The popover only loads pages from 127.0.0.1.
"""

from __future__ import annotations

import threading
import webbrowser

WIDTH = 340
HEIGHT = 480


def available() -> bool:
    try:
        import AppKit  # noqa: F401
        import WebKit  # noqa: F401
    except ImportError:
        return False
    return True


def _ns_image():
    import io

    from AppKit import NSImage
    from Foundation import NSData

    from siftctx import brand

    # The one-colour mark as a template image: macOS tints it to match the menu
    # bar (dark or light, highlighted when open), like the system's own icons.
    buf = io.BytesIO()
    brand.glyph_image(36).save(buf, "PNG")
    data = NSData.dataWithBytes_length_(buf.getvalue(), len(buf.getvalue()))
    img = NSImage.alloc().initWithData_(data)
    img.setSize_((16, 16))
    img.setTemplate_(True)
    return img


_CLASS = None  # ObjC class names are process-wide: define the class once
_BASE = "http://127.0.0.1:8787"


def _page() -> str:
    from importlib import resources

    return resources.files("siftctx").joinpath("popover.html").read_text("utf-8")


def run(port: int = 8787) -> None:
    global _CLASS, _BASE
    from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
    from PyObjCTools import AppHelper

    _BASE = f"http://127.0.0.1:{port}"
    if _CLASS is None:
        _CLASS = _define_class()
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    controller = _CLASS.alloc().init()
    app.setDelegate_(controller)
    AppHelper.runEventLoop(installInterrupt=True)


def _define_class():
    import objc
    from AppKit import (
        NSApp,
        NSEventMaskLeftMouseUp,
        NSEventMaskRightMouseUp,
        NSEventModifierFlagControl,
        NSEventTypeRightMouseUp,
        NSFont,
        NSMenu,
        NSMenuItem,
        NSPopover,
        NSPopoverBehaviorTransient,
        NSStatusBar,
        NSVariableStatusItemLength,
        NSViewController,
    )
    from Foundation import NSURL, NSMakeRect, NSMinYEdge, NSObject, NSTimer
    from WebKit import WKUserContentController, WKWebView, WKWebViewConfiguration

    from siftctx.tray import check_alerts, summary_text

    class SiftctxTrayController(NSObject, protocols=[objc.protocolNamed("WKScriptMessageHandler")]):
        def init(self):
            self = objc.super(SiftctxTrayController, self).init()
            if self is None:
                return None
            bar = NSStatusBar.systemStatusBar()
            self.item = bar.statusItemWithLength_(NSVariableStatusItemLength)
            button = self.item.button()
            button.setImage_(_ns_image())
            button.setImagePosition_(2)  # NSImageLeft: icon, then the text
            # Fixed-width digits, so the item doesn't jiggle as the number changes.
            button.setFont_(NSFont.monospacedDigitSystemFontOfSize_weight_(0, 0.23))
            button.setTarget_(self)
            button.setAction_("clicked:")
            button.sendActionOn_(NSEventMaskLeftMouseUp | NSEventMaskRightMouseUp)

            content = WKUserContentController.alloc().init()
            content.addScriptMessageHandler_name_(self, "siftctx")
            config = WKWebViewConfiguration.alloc().init()
            config.setUserContentController_(content)
            self.web = WKWebView.alloc().initWithFrame_configuration_(
                NSMakeRect(0, 0, WIDTH, HEIGHT), config
            )
            self.web.setNavigationDelegate_(self)
            try:  # let the popover's material show through (private key, best effort)
                self.web.setValue_forKey_(False, "drawsBackground")
            except Exception:
                pass
            view_controller = NSViewController.alloc().init()
            view_controller.setView_(self.web)
            self.popover = NSPopover.alloc().init()
            self.popover.setContentViewController_(view_controller)
            self.popover.setContentSize_((WIDTH, HEIGHT))
            self.popover.setBehavior_(NSPopoverBehaviorTransient)

            self.menu = NSMenu.alloc().init()
            for title, action in (
                ("Open dashboard", "openDashboard:"),
                ("Settings", "openSettings:"),
                (None, None),
                ("Quit menu-bar icon", "quit:"),
            ):
                if title is None:
                    self.menu.addItem_(NSMenuItem.separatorItem())
                    continue
                entry = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
                entry.setTarget_(self)
                self.menu.addItem_(entry)

            self.tick_(None)
            NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                15.0, self, "tick:", None, True
            )
            return self

        def tick_(self, _timer):
            try:
                short, lines = summary_text()
            except Exception:
                short, lines = "", ["Siftctx: no data yet"]
            button = self.item.button()
            button.setTitle_(" " + short if short else "")
            button.setToolTip_("Siftctx · " + " · ".join(lines))
            # Usage-limit alerts: an HTTP call, so off the main thread.
            port = int(_BASE.rsplit(":", 1)[1])
            threading.Thread(target=check_alerts, args=(port,), daemon=True).start()

        def clicked_(self, sender):
            event = NSApp.currentEvent()
            right = event is not None and (
                event.type() == NSEventTypeRightMouseUp
                or event.modifierFlags() & NSEventModifierFlagControl
            )
            if right:
                self.popover.performClose_(None)
                button = self.item.button()
                self.menu.popUpMenuPositioningItem_atLocation_inView_(
                    None, (0, button.bounds().size.height + 4), button
                )
                return
            if self.popover.isShown():
                self.popover.performClose_(None)
                return
            # The page ships with Siftctx, so the popover can say "not running"
            # when the service is down; its requests still go to 127.0.0.1.
            self.web.loadHTMLString_baseURL_(_page(), NSURL.URLWithString_(_BASE + "/siftctx/"))
            NSApp.activateIgnoringOtherApps_(True)
            self.popover.showRelativeToRect_ofView_preferredEdge_(
                sender.bounds(), sender, NSMinYEdge
            )

        # Stay on the local page: no links, dropped files or redirects elsewhere.
        def webView_decidePolicyForNavigationAction_decisionHandler_(self, _web, action, handler):
            url = str(action.request().URL().absoluteString() or "")
            handler(1 if url.startswith(_BASE + "/") or url == "about:blank" else 0)

        # Buttons in the popover page post a message: dashboard, settings, quit.
        def userContentController_didReceiveScriptMessage_(self, _content, message):
            name = str(message.body())
            if name.startswith("size:"):
                try:
                    height = min(max(int(float(name[5:])), 200), 900)
                except ValueError:
                    return
                self.popover.setContentSize_((WIDTH, height))
            elif name == "dashboard":
                self.openDashboard_(None)
            elif name == "settings":
                self.openSettings_(None)
            elif name == "accounts":
                self.popover.performClose_(None)
                webbrowser.open(_BASE + "/siftctx#accounts")
            elif name == "quit":
                self.quit_(None)

        def openDashboard_(self, _sender):
            self.popover.performClose_(None)
            webbrowser.open(f"{_BASE}/siftctx")

        def openSettings_(self, _sender):
            self.popover.performClose_(None)
            webbrowser.open(f"{_BASE}/siftctx#settings")

        def quit_(self, _sender):
            NSApp.terminate_(None)

    return SiftctxTrayController
