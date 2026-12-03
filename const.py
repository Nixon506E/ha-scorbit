DOMAIN = "scorbit"
CONF_API_KEY = "api_key"
CONF_MACHINES = "machines"
CONF_BASE_URL = "base_url"

DEFAULT_BASE_URL = "https://api.scorbit.io"
FEEDS_PATH = "/api/v2/data-feeds/"

PATH_LIST_MACHINES = f"{FEEDS_PATH}machines/"
PATH_CREATE_FEED = FEEDS_PATH
PATH_HEARTBEAT = f"{FEEDS_PATH}{{feed_id}}/heartbeat/"
PATH_DELETE_FEED = f"{FEEDS_PATH}{{feed_id}}/"

EVENT_UPDATE = "scorbit_update"
EVENT_MACHINES = "scorbit_machines"
EVENT_NEW_HIGH_SCORE = "scorbit_new_high_score"

STORAGE_KEY = f"{DOMAIN}_high_scores"
STORAGE_VERSION = 1
RETENTION_DAYS = 30
MAX_HIGH_SCORES = 5