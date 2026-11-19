"""存储、业务流程与页面共用的状态值。"""

# 持久化记录状态
ACTIVE = "active"
DISABLED = "disabled"
PUBLISHED = "published"
READY = "ready"
BLOCKED = "blocked"
CONFIRMED = "confirmed"
REJECTED = "rejected"
SUPERSEDED = "superseded"
PROFILE_CHANGED = "profile_changed"

# 评估与排序
UTILITY = "utility"
FEASIBILITY_URGENCY = "feasibility_urgency"
INFORMATION_NEEDED = "information_needed"
QUALIFIED = "qualified"
NOMINAL = "nominal"
UNKNOWN = "unknown"
INSUFFICIENT = "insufficient"
KNOWN = "known"
UNSUPPORTED = "unsupported"

# 操作结果
DUPLICATE = "duplicate"
INSERTED = "inserted"
IDEMPOTENT = "idempotent"
