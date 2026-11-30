"""What counts as a message worth showing.

WhatsApp stores many internal notices as `system` messages with no text (security code changed, encryption
notices, "joined WhatsApp", ...). A chat that holds nothing else is not a conversation, so it is hidden everywhere.
Known group events (added/removed/created/renamed) are kept. The alias of the message table must be `m`.
"""

VISIBLE_MESSAGE_SQL = "NOT (m.type = 'system' AND (m.system_kind IS NULL OR m.system_kind = 'other') AND COALESCE(m.text, '') = '')"
CHAT_HAS_VISIBLE_MESSAGE_SQL = (
    "EXISTS (SELECT 1 FROM message m WHERE m.chat_id = c.id AND " + VISIBLE_MESSAGE_SQL + ")"  # noqa: S608  # nosec B608 - constants
)

# Finished statements (built once from the constants above; no user input is ever concatenated).
_V = VISIBLE_MESSAGE_SQL
_HAS = CHAT_HAS_VISIBLE_MESSAGE_SQL
_LAST = "SELECT m.text, m.type, m.from_me, m.ts FROM message m WHERE m.chat_id = ? AND "
_ORDER = " ORDER BY m.ts DESC, m.id DESC LIMIT 1"
_ONE = "SELECT COUNT(*), COALESCE(SUM(ct.display_name IS NOT NULL), 0) FROM chat c JOIN contact ct ON ct.jid = c.jid WHERE ct.is_group = 0 AND "
_GRP = "SELECT COUNT(*) FROM chat c JOIN contact ct ON ct.jid = c.jid WHERE ct.is_group = 1 AND "
LAST_VISIBLE_MESSAGE_SQL = _LAST + _V + _ORDER  # nosec B608
ONE_TO_ONE_NAMING_SQL = _ONE + _HAS  # nosec B608
GROUP_CHATS_SQL = _GRP + _HAS  # nosec B608
HIDDEN_CHATS_SQL = "SELECT COUNT(*) FROM chat c WHERE NOT " + _HAS  # noqa: S608  # nosec B608
_REFRESH = "UPDATE chat SET last_message_ts = (SELECT MAX(m.ts) FROM message m WHERE m.chat_id = chat.id AND "
REFRESH_LAST_MESSAGE_TS_SQL = _REFRESH + _V + ")"  # nosec B608
