"""存储、业务流程与页面共用的状态值与日程项类型。"""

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
RESCHEDULED = "rescheduled"
WITHDRAWN = "withdrawn"

# 评估与排序
UTILITY = "utility"
FEASIBILITY_URGENCY = "feasibility_urgency"
INFORMATION_NEEDED = "information_needed"
QUALIFIED = "qualified"
NOMINAL = "nominal"
UNKNOWN = "unknown"
INSUFFICIENT = "insufficient"
KNOWN = "known"
NON_GAUSSIAN = "non_gaussian"
UNSUPPORTED = "unsupported"

# 操作结果
DUPLICATE = "duplicate"
INSERTED = "inserted"
IDEMPOTENT = "idempotent"
ALREADY_SCHEDULED = "already_scheduled"

# 日程项类型
KIND_TASK = "task"
KIND_PROPOSAL = "proposal"
KIND_RESERVATION = "reservation"
KIND_OUTAGE = "outage"
SCHEDULE_ITEM_KINDS = (KIND_TASK, KIND_PROPOSAL, KIND_RESERVATION, KIND_OUTAGE)
