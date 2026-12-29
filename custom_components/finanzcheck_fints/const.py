"""Konstanten der Integration."""

DOMAIN = "finanzcheck_fints"
SOURCE = "fints"
DEFAULT_URL = "https://fints1.atruvia.de/cgi-bin/hbciservlet"
DEFAULT_DAYS = 30
INTERVALS = {"0": 0, "6": 6, "12": 12, "24": 24}  # Stunden, 0 = nur von Hand

CONF_BLZ = "blz"
CONF_USER = "user"
CONF_URL = "url"
CONF_PRODUCT_ID = "product_id"
CONF_PIN = "pin"
CONF_PIN_ENC = "pin_encrypted"
CONF_MECHANISM = "tan_mechanism"
CONF_MEDIUM = "tan_medium"
CONF_ACCOUNTS = "accounts"
CONF_STORE_PIN = "store_pin"
CONF_INTERVAL = "interval"
CONF_DAYS = "days"
CONF_SET_BALANCES = "set_balances"

STATES = ["idle", "running", "waiting_approval", "ok", "pin_required", "approval_required", "error"]
