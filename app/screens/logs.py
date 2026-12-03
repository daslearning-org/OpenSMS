from threading import Thread

from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.menu import MDDropdownMenu

from kivy.lang import Builder
from kivy.clock import Clock
from kivy.core.clipboard import Clipboard
from kivy.properties import StringProperty
from kivy.metrics import dp, sp
from kivy.utils import platform
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.label import Label
from kivy.uix.recycleview import RecycleView
from kivy.uix.recycleboxlayout import RecycleBoxLayout

# local imports
from services.logSvc import LogService
from services.config import app_name

Builder.load_string('''

<LogRow>:
    orientation: "horizontal"
    size_hint_y: None
    height: dp(32)
    canvas.before:
        Color:
            rgba: 1, 1, 1, 1
        Rectangle:
            pos: self.pos
            size: self.size

    Label:
        text: root.text
        color: 0, 0, 0, 1
        font_size: sp(12)
        text_size: self.width, None
        halign: "left"
        valign: "middle"
        shorten: True

<LogBox>:
    orientation: "vertical"
    size_hint: 1, 1
    canvas.before:
        Color:
            rgba: 1, 1, 1, 1
        Rectangle:
            pos: self.pos
            size: self.size

    RecycleView:
        id: log_rv
        viewclass: "LogRow"

        RecycleBoxLayout:
            orientation: "vertical"
            default_size: None, dp(32)
            default_size_hint: 1, None
            size_hint_y: None
            height: self.minimum_height

''')

class LogRow(BoxLayout):
    text = StringProperty("")


class LogBox(MDBoxLayout):

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.app_name = app_name
        self.top_menu_items = {
            "Refresh": {
                "icon": "refresh",
                "action": "refresh",
            },
            "Copy Logs": {
                "icon": "content-copy",
                "action": "copy-logs",
            },
            "Clear Logs": {
                "icon": "broom",
                "action": "clear-logs",
            }
        }
        self.logger = LogService(self.app_name, platform)
        self._refresh_event = None
        self._last_lines = None

    def log_show(self, instance=None, top_back_btn=None):
        self._refresh_text()
        if self._refresh_event is None:
            self._refresh_event = Clock.schedule_interval(
                self._auto_refresh, 2
            )

        if instance:
            if top_back_btn:
                top_back_btn.opacity = 1
                top_back_btn.disabled = False
            # hamburger menu
            instance.opacity = 1
            instance.disabled = False
            menu_items = [
                {
                    "text": menu_key,
                    "leading_icon": self.top_menu_items[menu_key]["icon"],
                    "on_release": lambda x=menu_key: self.top_menu_callback(x),
                    "font_size": sp(36)
                } for menu_key in self.top_menu_items
            ]
            self.top_menu = MDDropdownMenu(
                items=menu_items,
                caller=instance
            )
            instance.on_release = self.show_top_menu

    def _auto_refresh(self, dt):
        self._refresh_text()

    def _refresh_text(self):
        logs = [
            line.strip()
            for line in self.logger.get_api_logs()[-500:]
            if line.strip()
        ]
        if logs == self._last_lines:
            return
        self._last_lines = logs
        rows = list(reversed(logs))
        if not rows:
            rows = ["No logs yet!"]
        self.ids.log_rv.data = [{"text": line} for line in rows]

    def show_top_menu(self, instance=None):
        self.top_menu.open()

    def top_menu_callback(self, text_item:str):
        self.top_menu.dismiss()
        menu = self.top_menu_items.get(text_item)
        action = menu.get("action", None)
        if action:
            if action == "clear-logs":
                self.clear_logs()
            elif action == "copy-logs":
                self.copy_logs()
            elif action == "refresh":
                self.log_show()

    def copy_logs(self):
        Clipboard.copy("\n".join(self.logger.get_api_logs()))

    def clear_logs(self, instance=None):
        self.ids.log_rv.data = []
        self._last_lines = None
        Thread(target=self.logger.clear_logs, daemon=True).start()
        Clock.schedule_once(lambda dt: self._refresh_text(), 0.3)

    def on_log_scr_exit(self, instance=None):
        if self._refresh_event is not None:
            self._refresh_event.cancel()
            self._refresh_event = None
        if instance:
            # hamburger menu
            instance.opacity = 0
            instance.disabled = True
