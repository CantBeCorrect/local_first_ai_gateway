"""Local First AI Gateway constants."""
DOMAIN = "local_first_ai_gateway"
CONF_URL = "url"
CONF_TOKEN = "token"
CONF_QUEUE_INTERVAL = "queue_interval"
CONF_SETTINGS_INTERVAL = "settings_interval"
CONF_STATUS_INTERVAL = "status_interval"
DEFAULT_QUEUE_INTERVAL = 5
DEFAULT_SETTINGS_INTERVAL = 15
DEFAULT_STATUS_INTERVAL = 15
PROFILE_NAMES = ("instant", "interactive", "background", "eventually", "private", "private-interactive")
PRIORITIES = ("background", "normal", "interactive", "instant")
