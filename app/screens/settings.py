from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.scrollview import MDScrollView
from kivymd.uix.button import MDButton, MDButtonIcon, MDButtonText
from kivymd.uix.textfield import MDTextField
from kivymd.uix.list import MDListItem
from kivymd.uix.label import MDLabel
from kivymd.uix.menu import MDDropdownMenu
from kivymd.uix.selectioncontrol import MDSwitch

from kivy.lang import Builder
from kivy.properties import StringProperty, BooleanProperty
from kivy.metrics import dp, sp

from services.webhookSvc import (
    DEFAULT_STRIP_MODE,
    STRIP_MODES,
)

STRIP_LABELS = {
    "none": "Keep the keyword",
    "keyword": "Remove keyword only",
    "keyword_and_separator": "Remove keyword and separator",
}

Builder.load_string('''

<ApiKeyTxtbox>:
    mode: "outlined"
    readonly: True
    #MDTextFieldTrailingIcon:
    #    icon: "content-copy"
    #    on_release: app.copy_api_key()

<WebhookCard>:
    orientation: "vertical"
    size_hint_y: None
    height: self.minimum_height
    padding: dp(8)
    spacing: dp(4)

    MDBoxLayout:
        orientation: "horizontal"
        size_hint_y: None
        height: dp(48)
        spacing: dp(2)

        MDLabel:
            text: root.title_text
            bold: True
            font_size: sp(16)
            shorten: True
            size_hint_x: 1

        MDSwitch:
            id: enabled_sw
            active: root.enabled
            on_active: root.enabled = self.active
            pos_hint: {"center_y": .5}

        MDButton:
            style: "text"
            size_hint_x: None
            width: dp(64)
            on_release: root.toggle_expanded()
            MDButtonText:
                text: root.expand_text

        MDButton:
            style: "text"
            size_hint_x: None
            width: dp(40)
            on_release: root.test_clicked()
            MDButtonIcon:
                icon: "send"

        MDButton:
            style: "text"
            size_hint_x: None
            width: dp(40)
            on_release: root.delete_clicked()
            MDButtonIcon:
                icon: "delete"

    MDBoxLayout:
        id: body
        orientation: "vertical"
        size_hint_y: None
        height: (self.minimum_height + dp(8)) if root.expanded else 0
        opacity: 1 if root.expanded else 0
        disabled: not root.expanded
        spacing: dp(4)

        MDLabel:
            text: "Name (optional)"
            font_size: sp(14)
            size_hint_y: None
            height: self.texture_size[1]
            text_size: self.width, None

        MDTextField:
            id: name_inp
            mode: "outlined"
            size_hint_x: 1
            size_hint_y: None
            height: dp(56)

        MDLabel:
            text: "Webhook URL (http:// or https://)"
            font_size: sp(14)
            size_hint_y: None
            height: self.texture_size[1]
            text_size: self.width, None

        MDTextField:
            id: url_inp
            mode: "outlined"
            font_size: sp(14)
            cursor: (0, 0)
            size_hint_x: 1
            size_hint_y: None
            height: dp(56)

        MDLabel:
            text: root.secret_label
            font_size: sp(14)
            size_hint_y: None
            height: self.texture_size[1]
            text_size: self.width, None

        MDBoxLayout:
            orientation: "horizontal"
            size_hint_y: None
            height: dp(56)
            spacing: dp(4)

            MDTextField:
                id: secret_inp
                mode: "outlined"
                password: True
                size_hint_x: 1
                size_hint_y: None
                height: dp(56)

            MDButton:
                style: "text"
                size_hint_x: None
                width: dp(64)
                on_release: root.clear_secret()
                MDButtonIcon:
                    icon: "close"

        MDBoxLayout:
            id: routing_box
            orientation: "vertical"
            size_hint_y: None
            height: (self.minimum_height + dp(8)) if root.routing_visible else 0
            opacity: 1 if root.routing_visible else 0
            disabled: not root.routing_visible
            spacing: dp(4)

            MDLabel:
                text: "Route keyword (e.g. #sales; empty = catch-all)"
                font_size: sp(14)
                size_hint_y: None
                height: self.texture_size[1]
                text_size: self.width, None

            MDTextField:
                id: keyword_inp
                mode: "outlined"
                size_hint_x: 1
                size_hint_y: None
                height: dp(56)

            MDLabel:
                text: "Prefix handling"
                font_size: sp(14)
                size_hint_y: None
                height: self.texture_size[1]
                text_size: self.width, None

            MDButton:
                id: strip_btn
                style: "tonal"
                size_hint_y: None
                height: dp(40)
                on_release: root.open_strip_menu(self)
                MDButtonText:
                    text: root.strip_label

        MDLabel:
            text: "Allowed senders (empty = all; one per line or comma-separated)"
            font_size: sp(14)
            size_hint_y: None
            height: self.texture_size[1]
            text_size: self.width, None

        MDTextField:
            id: allowed_inp
            mode: "outlined"
            multiline: True
            size_hint_x: 1
            size_hint_y: None
            height: dp(96)

        MDLabel:
            text: "Last delivery"
            font_size: sp(14)
            size_hint_y: None
            height: self.texture_size[1]
            text_size: self.width, None

        MDLabel:
            id: status_lbl
            text: "No deliveries yet"
            font_size: sp(14)
            size_hint_y: None
            height: self.texture_size[1]
            text_size: self.width, None

<SettingsBox>:
    orientation: "vertical"

    MDBoxLayout:
        orientation: "horizontal"
        adaptive_height: True
        adaptive_width: True
        spacing: dp(2)
        pos_hint: {"center_x": .5}

        MDButton:
            theme_bg_color: "Custom"
            md_bg_color: "green"
            on_release: app.save_settings(self)
            MDButtonIcon:
                icon: "floppy"
                color: "white"
            MDButtonText:
                text: "Save"
                color: "white"

        MDButton:
            theme_bg_color: "Custom"
            md_bg_color: "black"
            on_release: app.reset_settings(self)
            MDButtonIcon:
                icon: "undo"
                color: "white"
            MDButtonText:
                text: "Reset"
                color: "white"

    MDScrollView:
        do_scroll_x: False

        MDBoxLayout:
            id: main_scroll_bx
            orientation: "vertical"
            adaptive_height: True

            MDListItem:
                MDListItemLeadingIcon:
                    icon: "rocket-launch"
                MDListItemHeadlineText:
                    text: "Auto Start API Server"
                MDListItemSupportingText:
                    text: "Starts when app is launched"
                #MDListItemTertiaryText:
                #    text: "Tertiary text"
                MDSwitch:
                    id: auto_start_sw
                    pos_hint: {"center_y": 0.5}
                    icon_active: "check"
                    icon_inactive: "close"
                    icon_active_color: "green"
                    track_color_active: "green"
                    #active: True
                    on_release: app.save_settings(self, "switch")

            MDListItem:
                MDListItemLeadingIcon:
                    icon: "server-network"
                MDListItemHeadlineText:
                    text: "Port Number"
                MDListItemSupportingText:
                    text: "(1025 - 65535)"
                MDListItemTertiaryText:
                    text: "Restart the server"
                MDTextField:
                    id: port_no_inp
                    mode: "outlined"
                    input_filter: 'int'

            MDListItem:
                MDListItemLeadingIcon:
                    icon: "key"
                MDListItemHeadlineText:
                    text: "API Key"
                MDListItemSupportingText:
                    text: "Replace this phone's API key"
                MDListItemTertiaryText:
                    text: "Other API keys keep working"
                MDFabButton:
                    icon: "autorenew"
                    style: "small"
                    theme_bg_color: "Custom"
                    md_bg_color: "orange"
                    pos_hint: {'center_y': 0.5}
                    on_release: app.new_api_key_pop()

            MDListItem:
                MDListItemLeadingIcon:
                    icon: "webhook"
                MDListItemHeadlineText:
                    text: "Webhooks (Inbound SMS)"
                MDListItemSupportingText:
                    text: "With 2+ enabled, a prefix keyword chooses the URL"

            MDBoxLayout:
                id: webhook_cards_box
                orientation: "vertical"
                adaptive_height: True
                padding: [dp(8), 0, dp(8), 0]
                spacing: dp(8)

            MDBoxLayout:
                orientation: "vertical"
                adaptive_height: True
                padding: dp(8)
                spacing: dp(8)

                MDButton:
                    id: add_webhook_btn
                    style: "filled"
                    pos_hint: {"center_x": .5}
                    on_release: app.add_webhook_card()
                    MDButtonIcon:
                        icon: "plus"
                    MDButtonText:
                        text: "Add Webhook"

''')

class SettingsBox(MDBoxLayout):
    pass

class ApiKeyTxtbox(MDTextField):
    pass


class WebhookCard(MDBoxLayout):
    """One editable Webhook card in the Settings list."""

    enabled = BooleanProperty(False)
    expanded = BooleanProperty(True)
    routing_visible = BooleanProperty(True)
    title_text = StringProperty("Webhook")
    expand_text = StringProperty("Hide")
    strip_label = StringProperty(STRIP_LABELS[DEFAULT_STRIP_MODE])
    secret_label = StringProperty("Signing secret (optional)")
    secret_cleared = BooleanProperty(False)

    def __init__(self, app, webhook, index=0, **kwargs):
        self.app = app
        self.webhook = dict(webhook or {})
        self.index = index
        self._strip_mode = self.webhook.get(
            "strip_prefix", DEFAULT_STRIP_MODE
        )
        if self._strip_mode not in STRIP_MODES:
            self._strip_mode = DEFAULT_STRIP_MODE
        self._strip_menu = None
        self._secret_set = bool(self.webhook.get("secret_set"))
        super().__init__(**kwargs)
        self.ids.name_inp.text = self.webhook.get("name") or ""
        self.ids.url_inp.text = self.webhook.get("url") or ""
        self.ids.keyword_inp.text = self.webhook.get("keyword") or ""
        self.ids.allowed_inp.text = "\n".join(
            self.webhook.get("allowed_senders") or []
        )
        self.ids.url_inp.scroll_x = 0
        self.secret_label = (
            "Signing secret (a secret is set; leave blank to keep it)"
            if self._secret_set
            else "Signing secret (optional)"
        )
        self.enabled = bool(self.webhook.get("enabled", False))
        self.ids.name_inp.bind(text=lambda *_: self._update_title())
        self.ids.url_inp.bind(text=lambda *_: self._update_title())
        self._update_title()
        self._update_strip_label()
        self.expanded = True

    def _update_title(self):
        name = (self.ids.name_inp.text or "").strip()
        url = (self.ids.url_inp.text or "").strip()
        self.title_text = name or f"Webhook {self.index + 1}"

    def _update_strip_label(self):
        self.strip_label = STRIP_LABELS.get(
            self._strip_mode, STRIP_LABELS[DEFAULT_STRIP_MODE]
        )

    def toggle_expanded(self):
        self.expanded = not self.expanded
        self.expand_text = "Hide" if self.expanded else "Edit"

    def set_routing_visible(self, visible: bool):
        self.routing_visible = bool(visible)

    def open_strip_menu(self, caller):
        items = [
            {
                "text": STRIP_LABELS[mode],
                "on_release": (
                    lambda *args, mode=mode: self.set_strip_mode(mode)
                ),
            }
            for mode in STRIP_MODES
        ]
        self._strip_menu = MDDropdownMenu(
            caller=caller, items=items, position="bottom"
        )
        self._strip_menu.open()

    def set_strip_mode(self, mode: str):
        if mode not in STRIP_MODES:
            return
        self._strip_mode = mode
        self._update_strip_label()
        if self._strip_menu is not None:
            self._strip_menu.dismiss()
            self._strip_menu = None

    def clear_secret(self):
        self.ids.secret_inp.text = ""
        self.secret_cleared = True
        self.secret_label = "Signing secret (will be removed on Save)"

    def read(self) -> dict:
        entry = {
            "name": (self.ids.name_inp.text or "").strip(),
            "enabled": bool(self.enabled),
            "url": (self.ids.url_inp.text or "").strip(),
            "keyword": (self.ids.keyword_inp.text or "").strip(),
            "strip_prefix": self._strip_mode,
            "allowed_senders": self._parse_senders(),
        }
        if self.webhook.get("id"):
            entry["id"] = self.webhook["id"]
        secret = self.ids.secret_inp.text or ""
        if secret:
            entry["secret"] = secret
        elif self.secret_cleared:
            entry["secret"] = ""
        return entry

    def _parse_senders(self) -> list:
        text = self.ids.allowed_inp.text or ""
        senders = []
        for part in text.replace(",", "\n").splitlines():
            sender = part.strip()
            if sender:
                senders.append(sender)
        return senders

    def test_clicked(self):
        self.app.test_webhook_card(self)

    def delete_clicked(self):
        self.app.delete_webhook_card(self)

    def set_status(self, text: str):
        self.ids.status_lbl.text = text
