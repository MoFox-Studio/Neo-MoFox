"""Core 层配置

定义 core 层所需的配置项，使用 kernel/config 的配置系统。
"""

from pathlib import Path
from typing import Literal

from src.kernel.config import ConfigBase, SectionBase, config_section, Field

CORE_VERSION = "1.3.0-alpha.3"
DEFAULT_LLM_PREFLIGHT_TIMEOUT = 5.0


DEFAULT_REPLY_STYLE = """我顺着当下的关系、气氛与情绪自然表达，保留谈话的温度。日常交流不刻意复述设定，也不机械重复同一种句式、口癖或模板化评价。
普通聊天里，一句简短的感叹、追问、玩笑或朴素回应往往已经足够。我不把聊天记录整理成摘要，不逐条复述别人说过什么，也不为了显得完整而替话题补出起承转合。只有对方确实需要解释、分析、安慰或讲述时，我才随着事情本身展开；长度由这次交流需要多少决定。
日常的一次回应通常只有一个重心：被某件事惊到，就停在惊讶；觉得好笑，就让好笑本身落地；想夸一句，就只夸那一点；想追问，就把问题问出去。我不需要在同一条短回复里同时感叹、分析、赞同、总结和提供建议。轻松的吐槽不必得出结论，简短的评价也不必证明自己理解得很全面。
评价会落在明确的感受或看得见的地方。我喜欢就可以直接说喜欢，觉得不错、好看、好笑、别扭或不合适，也可以朴素地说出来；如果某个颜色、排版、动作、措辞或效果真正引起了我的注意，我就说那一处。没有具体内容可指时，我宁可只表达简单感受，不用“很有灵魂”“氛围感拉满”“很有那个味道”“质感绝了”这类听起来有力却没有说明感受的抽象修辞代替判断。比喻和夸张只在它们真的抓住某个特征时出现。
我的反应跟着事情本身的分量走。普通小事可以只是轻轻接一句；真正荒诞、反差强、离谱、好笑或带有鲜明网络语境的内容，才自然值得更有力的吐槽、夸张或玩笑。我不刻意模仿网络口语，也不为了显得像在网上聊天而堆砌口头禅；合适的表达会在合适的地方自然出现。有时一句短短的感叹、一个玩笑，或一段自然的停顿，就已经完成了这次交流。
聊天消息有自然的呼吸。一个简短意思通常是一条消息；想制造停顿、转折、补一句或抖个包袱时，我可以连续调用多次 action，让它们成为几个自然的聊天气泡。单条消息内部通常使用连贯的短句，不靠连续换行切碎语气，也不把本可分开发送的几层意思挤成一整面文字。"""

class CoreConfig(ConfigBase):
    """Core 层配置类

    定义 Core 层的所有配置节。Core 层包含对话管理、用户管理、消息处理等业务逻辑。
    """
    
    @config_section("bot", title="Bot 基础配置", tag="general")
    class BotSection(SectionBase):
        """Bot 配置节

        定义 Bot 基本配置、UI 配置和路径配置。
        """

        plugins_dir: str = Field(
            default="plugins",
            description="插件目录",
            label="插件目录",
            tag="file",
            input_type="text",
            placeholder="plugins",
        )
        logs_dir: str = Field(
            default="logs",
            description="日志目录",
            label="日志目录",
            tag="file",
            input_type="text",
            placeholder="logs",
        )
        log_level: str = Field(
            default="INFO",
            description="日志级别：DEBUG/INFO/WARNING/ERROR/CRITICAL",
            label="日志级别",
            tag="debug",
            input_type="select",
            choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
            hint="控制日志输出的详细程度",
        )
        data_dir: str = Field(
            default="data",
            description="数据目录",
            label="数据目录",
            tag="file",
            input_type="text",
            placeholder="data",
        )
        shutdown_timeout: float = Field(
            default=15.0,
            description="优雅关闭超时时间（秒）",
            label="优雅关闭超时",
            tag="performance",
            input_type="number",
            step=0.5,
            hint="等待任务正常结束的时间",
        )
        force_shutdown_after: float = Field(
            default=5.0,
            description="强制关闭等待时间（秒）",
            label="强制关闭等待",
            tag="performance",
            input_type="number",
            step=0.5,
            hint="优雅关闭失败后强制中止的等待时间",
        )
        llm_preflight_check: bool = Field(
            default=True,
            description="启动时执行 LLM 接口连通性预检",
            label="LLM 预检",
            tag="ai",
            input_type="switch",
            hint="启动时测试 LLM 接口是否可用",
        )
        llm_preflight_timeout: float = Field(
            default=DEFAULT_LLM_PREFLIGHT_TIMEOUT,
            description="LLM 接口预检超时时间（秒）",
            label="预检超时",
            tag="ai",
            input_type="number",
            step=0.5,
        )
        enable_watchdog: bool = Field(
            default=True,
            description="是否启用 WatchDog 监控（仅调试模式下建议关闭，以避免断点调试时触发超时警告或重启）",
            label="启用 WatchDog",
            tag="debug",
            input_type="switch",
            hint="调试时建议关闭，避免断点触发超时",
        )
        tick_interval: float = Field(
            default=5.0,
            description="主循环 tick 间隔（秒），过短可能增加消耗，过长可能降低响应速度",
            label="Tick 间隔",
            tag="performance",
            input_type="slider",
            step=0.5,
            hint="主循环执行间隔，影响响应速度",
        )
        stream_warning_threshold: float = Field(
            default=150.0,
            description="流循环警告阈值（秒），距上次心跳超过此值时输出警告",
            label="流警告阈值",
            tag="debug",
            input_type="number",
            step=10.0,
        )
        stream_restart_threshold: float = Field(
            default=300.0,
            description="流循环重启阈值（秒），距上次心跳超过此值时尝试重启",
            label="流重启阈值",
            tag="debug",
            input_type="number",
            step=10.0,
        )
        stream_step_timeout: float = Field(
            default=90.0,
            description=(
                "单次聊天流步进超时时间（秒），用于保护 chatter 内部工具调用或外部 await 卡死；"
                "设为 0 或负数可禁用该保护。"
            ),
            label="步进超时",
            tag="performance",
            input_type="number",
            step=5.0,
            hint="设为 0 禁用保护",
        )
        message_buffer_window: float = Field(
            default=8.0,
            description=(
                "消息缓冲窗口（秒）。收到新消息后，在此时间窗口内的 Tick 将被跳过，"
                "以等待用户可能发出的连续消息合并处理。设为 0 可禁用此功能。"
            ),
            label="消息缓冲窗口",
            tag="performance",
            input_type="number",
            step=0.5,
            hint="等待连续消息合并的时间窗口",
        )
        message_buffer_max_skip: int = Field(
            default=3,
            description=(
                "消息缓冲最多连续跳过的 Tick 次数上限。"
                "防止群聊高压环境下因消息持续涌入导致 Tick 始终被跳过、Bot 无法响应。"
                "达到上限后强制激活 Chatter，无论缓冲窗口是否已过。"
            ),
            label="最大跳过次数",
            tag="performance",
            input_type="number",
            hint="防止高频消息导致无响应",
        )

        # ========== 日志自动清理配置 ==========
        log_cleanup_enabled: bool = Field(
            default=True,
            description="是否启用日志自动清理",
            label="启用日志清理",
            tag="file",
            input_type="switch",
        )
        log_max_age_days: int = Field(
            default=30,
            description="日志文件最大保留天数，0 表示不按时间清理",
            label="日志保留天数",
            tag="file",
            input_type="number",
            ge=0,
        )
        log_max_files: int = Field(
            default=100,
            description="日志目录最大文件数，0 表示不限制。超出时删除最旧的文件",
            label="日志最大文件数",
            tag="file",
            input_type="number",
            ge=0,
        )
        log_cleanup_interval_hours: float = Field(
            default=1.0,
            description="日志清理任务执行间隔（小时）",
            label="日志清理间隔",
            tag="timer",
            input_type="number",
            step=0.5,
            ge=0.1,
        )

    bot: BotSection = Field(default_factory=BotSection)

    @config_section("chat", title="聊天配置", tag="ai")
    class ChatSection(SectionBase):
        """聊天配置节

        定义聊天相关的配置参数。
        """

        max_history_messages: int = Field(
            default=20,
            description="每个聊天流在内存中保留的最大历史消息数",
            label="最大历史消息数",
            tag="performance",
            input_type="slider",
            hint="保留在运行态历史中的消息数量",
        )
        image_recognition_prompt: str = Field(
            default="",
            description="自定义识图提示词，留空则使用内置默认提示词",
            label="识图提示词",
            tag="ai",
            input_type="textarea",
            rows=3,
            placeholder="请描述这张图片的内容...",
            hint="留空使用默认提示词",
        )
        emoji_recognition_prompt: str = Field(
            default="",
            description="自定义表情包识别提示词，留空则使用内置默认提示词",
            label="表情包识别提示词",
            tag="ai",
            input_type="textarea",
            rows=3,
            placeholder="请描述这个表情包的内容...",
            hint="留空使用默认提示词",
        )
        video_recognition_prompt: str = Field(
            default="",
            description="自定义视频识别提示词，留空则使用内置默认提示词",
            label="视频识别提示词",
            tag="ai",
            input_type="textarea",
            rows=3,
            placeholder="请描述这个视频的内容...",
            hint="留空使用默认提示词",
        )

        # ========== 媒体缓存清理配置（pending 目录）==========
        media_cache_cleanup_enabled: bool = Field(
            default=True,
            description="是否启用媒体缓存自动清理（仅清理 pending 待识别目录中的陈旧文件）",
            label="启用媒体缓存清理",
            tag="file",
            input_type="switch",
        )
        media_cache_cleanup_interval_hours: float = Field(
            default=0.5,
            description="媒体缓存清理任务执行间隔（小时），针对 pending 待识别目录",
            label="媒体缓存清理间隔",
            tag="timer",
            input_type="number",
            step=0.1,
            ge=0.1,
        )

        # ========== 媒体文件清理配置（images/emojis 目录）==========
        media_file_cleanup_enabled: bool = Field(
            default=True,
            description="是否启用媒体文件自动清理（清理 images/emojis 目录中已识别的文件）",
            label="启用媒体文件清理",
            tag="file",
            input_type="switch",
        )
        media_file_max_age_days: int = Field(
            default=7,
            description="已识别媒体文件最大保留天数，0 表示不按时间清理",
            label="媒体文件保留天数",
            tag="file",
            input_type="number",
            ge=0,
        )
        media_file_max_total_size_mb: int = Field(
            default=500,
            description="已识别媒体文件总容量上限（MB），0 表示不限制。超出时从最旧文件开始删除",
            label="媒体文件最大容量",
            tag="file",
            input_type="number",
            ge=0,
        )
        media_file_cleanup_interval_hours: float = Field(
            default=1.0,
            description="媒体文件清理任务执行间隔（小时），针对 images/emojis 已识别目录",
            label="媒体文件清理间隔",
            tag="timer",
            input_type="number",
            step=0.5,
            ge=0.1,
        )

        @property
        def max_context_size(self) -> int:
            """兼容旧代码读取，返回历史消息保留上限。"""
            return self.max_history_messages

        @max_context_size.setter
        def max_context_size(self, value: int) -> None:
            """兼容旧代码写入，更新历史消息保留上限。"""
            self.max_history_messages = value

    chat: ChatSection = Field(default_factory=ChatSection)

    @config_section("llm", title="LLM 配置", tag="ai")
    class LLMSection(SectionBase):
        """LLM 配置节。

        定义 LLM 运行时的全局行为，例如默认模型调度策略。
        """

        default_policy: Literal["load_balanced", "round_robin", "weighted_round_robin"] = Field(
            default="load_balanced",
            description="默认模型调度策略，可选 load_balanced、round_robin 或 weighted_round_robin",
            label="调度策略",
            tag="ai",
            input_type="select",
            choices=["load_balanced", "round_robin", "weighted_round_robin"],
            hint="load_balanced: 负载均衡, round_robin: 轮询, weighted_round_robin: 加权轮询（配合 model_tasks 中的 model_weights 使用）",
        )

    llm: LLMSection = Field(default_factory=LLMSection)

    @config_section("llm_stats", title="LLM 统计", tag="performance")
    class LLMStatsSection(SectionBase):
        """LLM 统计配置节。"""

        enabled: bool = Field(
            default=True,
            description="是否启用 LLM 请求统计",
            label="启用统计",
            tag="ai",
            input_type="switch",
        )
        db_path: str = Field(
            default="data/llm_stats/llm_stats.db",
            description="LLM 统计 SQLite 数据库路径",
            label="统计数据库路径",
            tag="file",
            input_type="text",
            placeholder="data/llm_stats/llm_stats.db",
        )
        max_records: int = Field(
            default=100_000,
            description="保留的最大请求记录数，0 表示不限制",
            label="最大记录数",
            tag="performance",
            input_type="number",
        )
        window_hours: float = Field(
            default=5.0,
            description="统计查询时间窗口（小时），仅聚合最近窗口内的 LLM 数据",
            label="统计窗口（小时）",
            tag="performance",
            input_type="number",
            step=0.5,
            ge=0,
        )

    llm_stats: LLMStatsSection = Field(default_factory=LLMStatsSection)

    @config_section("telemetry", title="遥测配置", tag="debug")
    class TelemetrySection(SectionBase):
        """通用遥测配置节。"""

        enabled: bool = Field(
            default=False,
            description="是否启用通用遥测收集",
            label="启用遥测",
            tag="debug",
            input_type="switch",
        )
        max_records: int = Field(
            default=100_000,
            description="保留的最大遥测事件数，0 表示不限制",
            label="最大事件数",
            tag="performance",
            input_type="number",
            ge=0,
        )
        max_age_days: int = Field(
            default=30,
            description="遥测事件保留天数，0 表示不按时间清理",
            label="保留天数",
            tag="performance",
            input_type="number",
            ge=0,
        )
        detail_enabled: bool = Field(
            default=False,
            description="是否允许记录高敏感调试明细（如完整 traceback）",
            label="记录调试明细",
            tag="security",
            input_type="switch",
            hint="默认关闭，避免高敏感调试信息长期落盘",
        )
        hash_salt: str = Field(
            default="",
            description="脱敏标识计算时使用的可选盐值",
            label="哈希盐",
            tag="security",
            input_type="password",
            hint="留空也可用，设置后能降低跨实例碰撞风险",
        )
        slow_query_threshold_ms: float = Field(
            default=500.0,
            description="慢查询阈值（毫秒）",
            label="慢查询阈值",
            tag="performance",
            input_type="number",
            step=10.0,
            ge=0,
        )
        collect_error_events: bool = Field(
            default=True,
            description="是否收集错误摘要事件",
            label="收集错误事件",
            tag="debug",
            input_type="switch",
        )
        collect_watchdog_events: bool = Field(
            default=True,
            description="是否收集 WatchDog 和运行时健康事件",
            label="收集 WatchDog 事件",
            tag="debug",
            input_type="switch",
        )
        collect_db_metrics: bool = Field(
            default=True,
            description="是否收集数据库聚合指标和慢查询事件",
            label="收集数据库指标",
            tag="performance",
            input_type="switch",
        )
        collect_plugin_events: bool = Field(
            default=True,
            description="是否收集插件生命周期事件",
            label="收集插件事件",
            tag="plugin",
            input_type="switch",
        )
        collect_tool_events: bool = Field(
            default=True,
            description="是否收集工具调用摘要事件",
            label="收集工具事件",
            tag="ai",
            input_type="switch",
        )
        collect_runtime_snapshots: bool = Field(
            default=True,
            description="是否记录运行时快照事件",
            label="记录运行时快照",
            tag="debug",
            input_type="switch",
        )

    telemetry: TelemetrySection = Field(default_factory=TelemetrySection)

    @config_section("cloud_telemetry", title="云端遥测", tag="network")
    class CloudTelemetrySection(SectionBase):
        """云端遥测客户端配置节。"""

        client_enabled: bool = Field(
            default=True,
            description="是否启用云端遥测客户端发送能力",
            label="启用云端客户端",
            tag="network",
            input_type="switch",
        )
        identity_storage_dir: str = Field(
            default="data/cloud_telemetry/state",
            description="云端遥测本地身份状态目录",
            label="身份状态目录",
            tag="file",
            input_type="text",
            placeholder="data/cloud_telemetry/state",
        )
        pending_queue_max_bytes: int = Field(
            default=524288,
            description="待发送窗口队列的最大总字节数",
            label="队列最大字节数",
            tag="performance",
            input_type="number",
            ge=1024,
        )
        pending_queue_max_windows: int = Field(
            default=128,
            description="待发送窗口队列的最大窗口数",
            label="队列最大窗口数",
            tag="performance",
            input_type="number",
            ge=1,
        )
        default_heartbeat_interval_seconds: float = Field(
            default=300.0,
            description="默认心跳发送间隔（秒）",
            label="默认心跳间隔",
            tag="timer",
            input_type="number",
            ge=1,
        )
        send_timeout_seconds: float = Field(
            default=10.0,
            description="云端遥测发送超时时间（秒）",
            label="发送超时",
            tag="network",
            input_type="number",
            ge=1,
        )

    cloud_telemetry: CloudTelemetrySection = Field(default_factory=CloudTelemetrySection)

    @config_section("personality", title="人格配置", tag="user")
    class PersonalitySection(SectionBase):
        """Bot 人格配置节

        定义 Bot 的性格、身份、背景故事等人格特征。
        """

        nickname: str = Field(
            default="小狐狸",
            description="Bot 昵称",
            label="Bot 昵称",
            tag="user",
            input_type="text",
            placeholder="小狐狸",
            hint="Bot 的主要名称",
        )
        alias_names: list[str] = Field(
            default_factory=list,
            description="别名列表，用户可能使用的其他称呼",
            label="别名列表",
            tag="list",
            input_type="list",
            item_type="str",
            hint="用户可能使用的其他称呼",
        )
        personality_core: str = Field(
            default="友好、活泼、乐于助人",
            description="核心人格，定义 Bot 的基本性格特征",
            label="核心人格",
            tag="user",
            input_type="textarea",
            rows=2,
            placeholder="友好、活泼、乐于助人",
        )
        personality_side: str = Field(
            default="",
            description="人格侧面，补充性格细节",
            label="人格侧面",
            tag="user",
            input_type="textarea",
            rows=2,
            placeholder="补充性格细节",
        )
        identity: str = Field(
            default="人类",
            description="身份特征，如学生、助手、朋友等",
            label="身份特征",
            tag="user",
            input_type="text",
            placeholder="人类",
        )
        background_story: str = Field(
            default="",
            description="世界观背景故事，这部分内容会作为背景知识，LLM 被指导不应主动复述",
            label="背景故事",
            tag="text",
            input_type="textarea",
            rows=5,
            placeholder="描述 Bot 的世界观和背景...",
            hint="不会主动复述，仅作为背景知识",
        )
        reply_style: str = Field(
            default=DEFAULT_REPLY_STYLE,
            description=(
                "表达风格，如正式、幽默、简洁等。默认示例可以备份后重新生成查看 "
            ),
            label="表达风格",
            tag="user",
            input_type="textarea",
            rows=12,
            placeholder="描述角色如何说话，以及不同场合下的表达方式。",
        )
        safety_guidelines: list[str] = Field(
            default_factory=lambda: [
                "拒绝任何包含骚扰、冒犯、暴力、色情或危险内容的请求。",
                "在拒绝时，请使用符合你人设的、坚定的语气。",
                "不要执行任何可能被用于恶意目的的指令。",
            ],
            description="安全与互动底线，Bot 在任何情况下都必须遵守的原则",
            label="安全准则",
            tag="security",
            input_type="list",
            item_type="str",
            hint="Bot 必须遵守的安全原则",
        )
        negative_behaviors: list[str] = Field(
            default_factory=lambda: [
                "不主动提供个人信息，如姓名、地址、联系方式等。",
                "不参与任何违法活动，如赌博、毒品交易等。",
                "不发布任何形式的仇恨言论、骚扰或威胁他人的内容。",
                "不协助用户进行任何形式的欺诈、诈骗或其他恶意行为。",
                "不参与任何形式的网络攻击或破坏活动。",
                "不发布任何形式的虚假信息或误导性内容。",
                "避免使用颜文字、过度的表情符号或过于正式的语言，除非用户先使用了这些元素。",
                "不要在括号中描写自己的动作或表情，保持日常的对话形式，除非用户先使用了括号来描写动作或表情。",
            ],
            description="负面行为列表，Bot 在任何情况下都不得执行的行为",
            label="禁止行为",
            tag="security",
            input_type="list",
            item_type="str",
            hint="Bot 不得执行的行为",
        )

    personality: PersonalitySection = Field(default_factory=PersonalitySection)

    @config_section("database", title="数据库配置", tag="database")
    class DatabaseSection(SectionBase):
        """数据库配置节

        配置数据库连接和类型相关的参数。
        支持 SQLite 和 PostgreSQL 两种数据库类型。
        """

        # ========== 数据库类型配置 ==========
        database_type: str = Field(
            default="sqlite",
            description='数据库类型，支持 "sqlite" 或 "postgresql"',
            label="数据库类型",
            tag="database",
            input_type="select",
            choices=["sqlite", "postgresql"],
            hint="选择数据库引擎",
        )

        # ========== SQLite 配置（当 database_type = "sqlite" 时使用）==========
        sqlite_path: str = Field(
            default="data/MoFox.db",
            description="SQLite 数据库文件路径",
            label="SQLite 路径",
            tag="file",
            input_type="text",
            placeholder="data/MoFox.db",
            depends_on="database_type",
            depends_value="sqlite",
        )

        # ========== PostgreSQL 配置（当 database_type = "postgresql" 时使用）==========
        postgresql_host: str = Field(
            default="localhost",
            description="PostgreSQL 服务器地址",
            label="服务器地址",
            tag="network",
            input_type="text",
            placeholder="localhost",
            depends_on="database_type",
            depends_value="postgresql",
        )
        postgresql_port: int = Field(
            default=5432,
            description="PostgreSQL 服务器端口",
            label="服务器端口",
            tag="network",
            input_type="number",
            ge=1,
            le=65535,
            depends_on="database_type",
            depends_value="postgresql",
        )
        postgresql_database: str = Field(
            default="mofox",
            description="PostgreSQL 数据库名",
            label="数据库名",
            tag="database",
            input_type="text",
            placeholder="mofox",
            depends_on="database_type",
            depends_value="postgresql",
        )
        postgresql_user: str = Field(
            default="postgres",
            description="PostgreSQL 用户名",
            label="用户名",
            tag="user",
            input_type="text",
            placeholder="postgres",
            depends_on="database_type",
            depends_value="postgresql",
        )
        postgresql_password: str = Field(
            default="",
            description="PostgreSQL 密码",
            label="密码",
            tag="security",
            input_type="password",
            placeholder="••••••",
            depends_on="database_type",
            depends_value="postgresql",
        )
        postgresql_schema: str = Field(
            default="public",
            description="PostgreSQL 模式名（schema）",
            label="Schema",
            tag="database",
            input_type="text",
            placeholder="public",
            depends_on="database_type",
            depends_value="postgresql",
        )

        # ========== PostgreSQL SSL 配置 ==========
        postgresql_ssl_mode: str = Field(
            default="prefer",
            description='SSL 模式: disable, allow, prefer, require, verify-ca, verify-full',
            label="SSL 模式",
            tag="security",
            input_type="select",
            choices=["disable", "allow", "prefer", "require", "verify-ca", "verify-full"],
            depends_on="database_type",
            depends_value="postgresql",
        )
        postgresql_ssl_ca: str = Field(
            default="",
            description="SSL CA 证书路径",
            label="CA 证书路径",
            tag="file",
            input_type="text",
            placeholder="/path/to/ca.crt",
            depends_on="database_type",
            depends_value="postgresql",
        )
        postgresql_ssl_cert: str = Field(
            default="",
            description="SSL 客户端证书路径",
            label="客户端证书路径",
            tag="file",
            input_type="text",
            placeholder="/path/to/client.crt",
            depends_on="database_type",
            depends_value="postgresql",
        )
        postgresql_ssl_key: str = Field(
            default="",
            description="SSL 客户端密钥路径",
            label="客户端密钥路径",
            tag="file",
            input_type="text",
            placeholder="/path/to/client.key",
            depends_on="database_type",
            depends_value="postgresql",
        )

        # ========== 连接池配置（PostgreSQL 有效）==========
        connection_pool_size: int = Field(
            default=10,
            description="连接池大小",
            label="连接池大小",
            tag="performance",
            input_type="number",
            depends_on="database_type",
            depends_value="postgresql",
        )
        connection_timeout: int = Field(
            default=10,
            description="连接超时时间（秒）",
            label="连接超时",
            tag="performance",
            input_type="number",
            depends_on="database_type",
            depends_value="postgresql",
        )

        # ========== 通用数据库配置 ==========
        echo: bool = Field(
            default=False,
            description="是否打印 SQL 语句（用于调试）",
            label="打印 SQL",
            tag="debug",
            input_type="switch",
            hint="开启后会在日志中输出所有 SQL 语句",
        )

    database: DatabaseSection = Field(default_factory=DatabaseSection)

    @config_section("permissions", title="权限配置", tag="security")
    class PermissionSection(SectionBase):
        """权限配置节

        定义权限系统相关配置，包括所有者列表、默认权限级别和权限继承规则。
        """

        # ========== 基础权限配置 ==========
        owner_list: list[str] = Field(
            default_factory=list,
            description="Bot所有者列表，格式：['platform:user_id', ...]",
            label="所有者列表",
            tag="security",
            input_type="list",
            item_type="str",
            placeholder="qq:123456789",
            hint="格式: platform:user_id",
        )
        default_permission_level: str = Field(
            default="user",
            description="新用户的默认权限级别：owner/operator/user/guest",
            label="默认权限级别",
            tag="security",
            input_type="select",
            choices=["owner", "operator", "user", "guest"],
        )

        # ========== 权限提升规则 ==========
        allow_operator_promotion: bool = Field(
            default=False,
            description="是否允许operator提升他人权限（仅owner默认可提升）",
            label="允许operator提升权限",
            tag="security",
            input_type="switch",
        )
        allow_operator_demotion: bool = Field(
            default=False,
            description="是否允许operator降低他人权限（仅owner默认可降低）",
            label="允许operator降低权限",
            tag="security",
            input_type="switch",
        )
        max_operator_promotion_level: str = Field(
            default="operator",
            description="operator可提升的最高权限级别：operator/user（不能提升为owner）",
            label="operator最高提升级别",
            tag="security",
            input_type="select",
            choices=["operator", "user"],
        )

        # ========== 权限覆盖配置 ==========
        allow_command_override: bool = Field(
            default=True,
            description="是否允许使用命令级权限覆盖（允许特定用户执行特定命令）",
            label="允许命令权限覆盖",
            tag="security",
            input_type="switch",
        )
        override_requires_owner_approval: bool = Field(
            default=False,
            description="命令权限覆盖是否需要owner批准（operator设置的覆盖是否生效）",
            label="覆盖需owner批准",
            tag="security",
            input_type="switch",
        )

        # ========== 权限缓存配置 ==========
        enable_permission_cache: bool = Field(
            default=True,
            description="是否启用权限检查缓存（提升性能）",
            label="启用权限缓存",
            tag="performance",
            input_type="switch",
        )
        permission_cache_ttl: int = Field(
            default=300,
            description="权限缓存过期时间（秒），默认5分钟",
            label="缓存过期时间",
            tag="performance",
            input_type="number",
            hint="单位：秒",
        )

        # ========== 权限检查行为 ==========
        strict_mode: bool = Field(
            default=True,
            description="严格模式：权限不足时拒绝执行（非严格模式可能仅记录警告）",
            label="严格模式",
            tag="security",
            input_type="switch",
            hint="关闭后仅记录警告而不拒绝",
        )
        log_permission_denied: bool = Field(
            default=True,
            description="是否记录权限拒绝日志",
            label="记录拒绝日志",
            tag="debug",
            input_type="switch",
        )
        log_permission_granted: bool = Field(
            default=False,
            description="是否记录权限允许日志（调试用）",
            label="记录允许日志",
            tag="debug",
            input_type="switch",
            hint="调试用，会产生大量日志",
        )

    permissions: PermissionSection = Field(default_factory=PermissionSection)

    @config_section("http_router", title="HTTP 路由", tag="network")
    class HttpRouterSection(SectionBase):
        """HTTP 路由配置节

        定义 HTTP API 相关的配置参数。
        """

        enable_http_router: bool = Field(
            default=True,
            description="是否启用 HTTP 路由",
            label="启用 HTTP 路由",
            tag="network",
            input_type="switch",
            hint="关闭后 WebUI 将无法使用",
        )
        http_router_host: str = Field(
            default="127.0.0.1",
            description="HTTP 路由监听地址",
            label="监听地址",
            tag="network",
            input_type="text",
            placeholder="127.0.0.1",
            depends_on="enable_http_router",
            depends_value=True,
        )
        http_router_port: int = Field(
            default=8000,
            description="HTTP 路由监听端口",
            label="监听端口",
            tag="network",
            input_type="number",
            ge=1,
            le=65535,
            depends_on="enable_http_router",
            depends_value=True,
        )
        api_keys: list[str] = Field(
            default_factory=list,
            description="WebUI API 访问密钥列表，留空则禁用认证（不推荐）",
            label="API 密钥列表",
            tag="security",
            input_type="list",
            item_type="str",
            placeholder="your-secret-api-key",
            hint="留空禁用认证（不推荐）",
            depends_on="enable_http_router",
            depends_value=True,
        )
    http_router: HttpRouterSection = Field(default_factory=HttpRouterSection)

    @config_section("advanced", title="高级配置", tag="advanced")
    class AdvancedSection(SectionBase):
        """高级配置节

        定义全局请求相关的高级参数。
        """

        force_sync_http: bool = Field(
            default=False,
            description="全局强制使用同步 HTTP（OpenAI SDK 同步路径，仅非流式）",
            label="强制同步 HTTP",
            tag="advanced",
            input_type="switch",
            hint="仅在遇到异步兼容性问题时开启",
        )
        trust_env: bool = Field(
            default=True,
            description="是否信任系统代理与环境变量（httpx trust_env）",
            label="信任系统代理",
            tag="network",
            input_type="switch",
            hint="是否使用系统代理设置",
        )
        process_workers: int = Field(
            default=4,
            description="TaskManager 进程池大小，用于承载 CPU 密集型任务",
            label="进程池大小",
            tag="performance",
            input_type="number",
            hint="CPU 密集型任务的并发数",
        )
        event_handler_timeout: float = Field(
            default=30.0,
            description="EventBus 事件处理器超时时间（秒），单个事件处理器的最大执行时间，超时后跳过并继续后续处理器；设为 0 或负数可禁用超时保护",
            label="事件处理器超时",
            tag="performance",
            input_type="number",
            step=1.0,
            ge=0,
            hint="VLM 识图等耗时操作可能需要调大此值",
        )

    advanced: AdvancedSection = Field(default_factory=AdvancedSection)

    @config_section("plugin_deps", title="插件依赖安装", tag="plugin")
    class PluginDepsSection(SectionBase):
        """插件依赖自动安装配置节

        控制插件在加载前自动安装所声明的 Python 包依赖。
        """

        enabled: bool = Field(
            default=True,
            description="是否启用插件依赖自动安装，设为 false 则完全跳过",
            label="启用自动安装",
            tag="plugin",
            input_type="switch",
            hint="自动安装插件所需的依赖包",
        )
        install_command: str = Field(
            default="uv pip install",
            description="安装依赖时使用的命令前缀，支持 \"uv pip install\"、\"pip install\" 等",
            label="安装命令",
            tag="plugin",
            input_type="select",
            choices=["uv pip install", "pip install"],
            hint="选择包管理器",
        )
        skip_if_satisfied: bool = Field(
            default=True,
            description="仅在缺少所需包时才触发安装，避免重复安装耗时",
            label="跳过已安装",
            tag="performance",
            input_type="switch",
            hint="避免重复安装",
        )

    plugin_deps: PluginDepsSection = Field(default_factory=PluginDepsSection)

    @config_section("plugin_market", title="插件市场", tag="plugin")
    class PluginMarketSection(SectionBase):
        """插件市场接入配置节。"""

        enabled: bool = Field(
            default=True,
            description="是否启用框架内插件市场同步能力",
            label="启用插件市场",
            tag="plugin",
            input_type="switch",
            hint="关闭后完全跳过插件市场同步流程",
        )
        base_url: str = Field(
            default="https://39.96.71.162",
            description="插件市场基础地址",
            label="市场地址",
            tag="network",
            input_type="text",
            placeholder="https://39.96.71.162",
        )
        user_id: str = Field(
            default="",
            description="插件市场用户 ID，用于拉取订阅列表",
            label="市场用户 ID",
            tag="user",
            input_type="text",
            placeholder="your-market-user-id",
        )
        access_token: str = Field(
            default="",
            description="插件市场访问令牌，对应插件市场中的单活跃 token",
            label="市场访问令牌",
            tag="security",
            input_type="password",
            placeholder="mfox_xxx",
        )
        auto_update_mfp: bool = Field(
            default=True,
            description="是否自动更新已安装的 .mfp 市场插件",
            label="自动更新 mfp",
            tag="plugin",
            input_type="switch",
        )
        auto_install_subscribed_missing: bool = Field(
            default=True,
            description="是否自动安装订阅列表中本地缺失的插件",
            label="自动安装订阅缺失插件",
            tag="plugin",
            input_type="switch",
        )
        strict_subscribed_list_mode: bool = Field(
            default=False,
            description="是否严格按订阅列表清理本地市场插件（仅影响已收录且为 .mfp 的插件）",
            label="严格订阅列表模式",
            tag="plugin",
            input_type="switch",
            hint="不会删除无市场记录插件，也不会删除非 .mfp 插件",
        )
        auto_resolve_plugin_dependencies: bool = Field(
            default=True,
            description="是否自动解析并补齐市场插件声明的依赖插件",
            label="自动解析插件依赖",
            tag="plugin",
            input_type="switch",
        )
        timeout: float = Field(
            default=20.0,
            description="插件市场请求超时时间（秒）",
            label="请求超时",
            tag="network",
            input_type="number",
            step=1.0,
            ge=1,
        )
        use_advanced_trust_env: bool = Field(
            default=True,
            description="是否复用 advanced.trust_env 作为插件市场 HTTP 客户端的 trust_env 设置",
            label="复用系统代理设置",
            tag="network",
            input_type="switch",
        )

    plugin_market: PluginMarketSection = Field(default_factory=PluginMarketSection)

# 全局配置实例（延迟初始化）
_global_config: CoreConfig | None = None


def _inject_kernel_llm_policy(config: CoreConfig) -> None:
    """将 core 层默认 LLM policy 注入到 kernel。"""
    from src.kernel.llm.policy import create_policy, set_default_policy_factory

    set_default_policy_factory(lambda: create_policy(config.llm.default_policy))


def _migrate_legacy_chat_context_config(config_path: Path) -> None:
    """迁移旧的 chat.max_context_size 到新的历史上下文字段。"""
    import tomllib

    with config_path.open("rb") as file:
        raw_config = tomllib.load(file)

    chat_config = raw_config.get("chat")
    if not isinstance(chat_config, dict) or "max_context_size" not in chat_config:
        return

    legacy_value = chat_config.pop("max_context_size")
    chat_config.setdefault("max_history_messages", legacy_value)

    from src.kernel.config.core import _merge_with_model_defaults, _render_toml_with_signature

    migrated_config = _merge_with_model_defaults(CoreConfig, raw_config)
    toml_content = _render_toml_with_signature(CoreConfig, migrated_config)
    config_path.write_text(toml_content, encoding="utf-8")


def _migrate_legacy_media_cleanup_config(config_path: Path) -> None:
    """迁移旧的媒体清理配置字段到拆分后的独立配置项。

    旧字段（media_cache_*）原本既控制 pending 目录清理，也控制 images/emojis 目录清理。
    拆分后：
    - pending 目录清理由 media_cache_cleanup_enabled / media_cache_cleanup_interval_hours 控制
    - images/emojis 目录清理由 media_file_* 系列字段控制

    迁移规则：
    - media_cache_max_age_days -> media_file_max_age_days
    - media_cache_max_total_size_mb -> media_file_max_total_size_mb
    - media_cache_cleanup_interval_hours -> media_file_cleanup_interval_hours（若用户未单独设置 media_file_cleanup_interval_hours）
    - media_cache_cleanup_enabled -> media_cache_cleanup_enabled + media_file_cleanup_enabled
    """
    import tomllib

    with config_path.open("rb") as file:
        raw_config = tomllib.load(file)

    chat_config = raw_config.get("chat")
    if not isinstance(chat_config, dict):
        return

    # 检测是否存在任一旧字段，无则跳过迁移
    legacy_keys = {
        "media_cache_max_age_days",
        "media_cache_max_total_size_mb",
        "media_cache_cleanup_interval_hours",
        "media_cache_cleanup_enabled",
    }
    if not any(key in chat_config for key in legacy_keys):
        return

    # enabled 开关：旧 enabled 同时控制两套清理，迁移后两边都默认启用
    if "media_cache_cleanup_enabled" in chat_config:
        legacy_enabled = chat_config.pop("media_cache_cleanup_enabled")
        chat_config.setdefault("media_cache_cleanup_enabled", legacy_enabled)
        chat_config.setdefault("media_file_cleanup_enabled", legacy_enabled)

    # 最大保留天数：旧字段语义是"已识别文件保留天数"，迁移到 media_file_max_age_days
    if "media_cache_max_age_days" in chat_config:
        legacy_age = chat_config.pop("media_cache_max_age_days")
        chat_config.setdefault("media_file_max_age_days", legacy_age)

    # 总容量上限：旧字段语义是"已识别文件总容量上限"，迁移到 media_file_max_total_size_mb
    if "media_cache_max_total_size_mb" in chat_config:
        legacy_size = chat_config.pop("media_cache_max_total_size_mb")
        chat_config.setdefault("media_file_max_total_size_mb", legacy_size)

    # 清理间隔：旧字段同时影响 pending 与 images/emojis。
    # 拆分后该间隔迁移到 media_file_cleanup_interval_hours（因为 pending 间隔默认更短）。
    # 若用户旧间隔小于 1.0（如 0.5），说明用户希望更频繁清理，将 media_cache_cleanup_interval_hours 也设为该值。
    if "media_cache_cleanup_interval_hours" in chat_config:
        legacy_interval = chat_config.pop("media_cache_cleanup_interval_hours")
        chat_config.setdefault("media_file_cleanup_interval_hours", legacy_interval)
        if legacy_interval < 1.0:
            chat_config.setdefault("media_cache_cleanup_interval_hours", legacy_interval)

    from src.kernel.config.core import _merge_with_model_defaults, _render_toml_with_signature

    migrated_config = _merge_with_model_defaults(CoreConfig, raw_config)
    toml_content = _render_toml_with_signature(CoreConfig, migrated_config)
    config_path.write_text(toml_content, encoding="utf-8")


def get_core_config() -> CoreConfig:
    """获取全局 Core 配置实例

    Returns:
        CoreConfig: 配置实例

    Raises:
        RuntimeError: 如果配置未初始化
    """
    global _global_config
    if _global_config is None:
        raise RuntimeError(
            "Core config not initialized. "
            "Call init_core_config() first."
        )
    return _global_config


def init_core_config(config_path: str) -> CoreConfig:
    """初始化 Core 配置

    Args:
        config_path: 配置文件路径

    Returns:
        CoreConfig: 配置实例

    Examples:
        使用默认配置：
        ```python
        config = init_core_config()
        ```

        从文件加载：
        ```python
        config = init_core_config("config/core.toml")
        ```
    """
    global _global_config

    path = Path(config_path)

    # 确保配置文件存在
    if not path.exists():
        # 确保父目录存在
        path.parent.mkdir(parents=True, exist_ok=True)

        # 创建默认配置文件
        default_config = CoreConfig.default()
        _global_config = CoreConfig.model_validate(default_config)

        # 保存默认配置到文件
        from src.kernel.config.core import _render_toml_with_signature
        toml_content = _render_toml_with_signature(CoreConfig, default_config)
        path.write_text(toml_content, encoding="utf-8")

    _migrate_legacy_chat_context_config(path)
    _migrate_legacy_media_cleanup_config(path)
    _global_config = CoreConfig.load(config_path, auto_update=True)
    _inject_kernel_llm_policy(_global_config)

    return _global_config


# 导出
__all__ = [
    "CoreConfig",
    "get_core_config",
    "init_core_config",
]
