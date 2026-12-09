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
PROFILE_NAMES = ("instant", "interactive", "voice", "voice-private", "background", "eventually", "private", "private-interactive")
PRIORITIES = ("background", "normal", "interactive", "instant")
CONF_ARBITRATION_DRY_RUN = "arbitration_dry_run_enabled"
CONF_ARBITRATION_WINDOW_MS = "arbitration_window_ms"
DEFAULT_ARBITRATION_WINDOW_MS = 200
