# -*- coding: utf-8 -*-
"""
alt/spec.py — akshare 备用库的【表规格唯一真源】
=================================================
集中定义每张表的：接口、取数模式、布局、日期列、去重键、列映射。

为什么独立成文件：
  主库把表归属登记**按层散在多处**（2026-10-11 三轮架构审查 H-04 实测复核：
  **共 6 处**，原自评「4 处」为低估）——
    ① 定义层 config.py  BACKFILL_TARGETS(101) / DAILY_UPDATE_EXTRA(9)
    ② 索引层 config.py  TABLE_DATE_COL(79)
    ③ 体检层 config.py  DB_AUDIT_PKEYS(114)
    ④ 执行层 config.py  DAILY_UPDATE_GROUPS(2 组) / DAILY_UPDATE_EXEMPT(5) /
                        PERIODIC_UPDATE_TARGETS(2)
    ⑤ 迁移层 tools/db_migrate.py  DATE_COL（多候选逐列回退）
    ⑥ 白名单 tools/config_check.py NON_BACKFILL_TABLES（磁盘反向归属白名单）
  ⚠ ⑥ 与 ①~⑤ **不同层**：它登记的是"**不属于** BACKFILL_TARGETS 的表"
    （外部流水线产出），坐标系与其他五处相反，**不可并入**（故分开计数）。
  ⇒ 新增表须在 ① 登记；②③④ 的一致性已由 `tools/config_check.py` 判据
    ③⑤b⑥⑦ 与回归 R10/R11 机检拦截（不再依赖人工"记得改几处"）。
  alt 库把规格收敛到本文件一处，从结构上消除"多处不同步"问题。

⚠ 三条关键纪律（都由实测踩坑得出）：
  1. layout="by_year" 时一个文件含全市场数据 → 去重键必须含标的列或
     subset="*"；若只用日期列判重，同一天的全部行会被整批删光。
  2. enum 模式 concat 多组结果 → 必须写入"枚举值标识列"，否则不同枚举值
     的同日数据会互相判重。
  3. 按日型接口（如涨停池）返回数据**不含日期列**，必须由调用方注入
     （见 inject_date 标志）。
"""

from dataclasses import dataclass, field


@dataclass
class TableSpec:
    """一张表的完整取数与落盘规格"""

    name: str  # alt 库中的表名（目录名）
    func: str  # akshare 函数名
    tier: str = "P0"  # 优先级
    layout: str = "single"  # single | by_year
    date_col: str = "date"  # 落盘后的日期列名（统一 YYYYMMDD 字符串）

    # 源数据的日期列名；None 表示源数据不含日期列（按日型接口），需注入
    src_date_col: str | None = None

    # 去重键。列表=复合主键（运行时会校验列是否存在，缺失则回退全列判重）
    # "*" = 全列判重
    subset: list | str | None = None

    # 接口的日期参数名（如涨停池的 "date"）。None = 接口不接受日期参数。
    # 与 src_date_col 的区别：date_param 管"怎么调接口"，src_date_col 管"怎么读结果"
    date_param: str | None = None
    # 日期参数的回溯天数（DB-R11a；2026-10-30）。
    #   0（默认）= 把 target_date 原样传给 date_param（既有行为，zt_pool 族 6 张依赖）。
    #   N > 0    = 传 (target_date − N 个交易日)，用于"当日数据次日才发布"的源
    #              （实证 fund_etf_scale_sse：当日 KeyError、T-1 有 923 行）。
    #   ⚠ 必须按**交易日**回溯（common.calendar.prev_trade_dates），不许用 Timedelta。
    date_param_lag_days: int = 0

    mode: str = "once"  # once=无参 | enum=按参数枚举多次
    params: dict = field(default_factory=dict)  # 固定参数
    enum_param: str | None = None  # enum 参数名
    enum_values: list = field(default_factory=list)
    enum_col: str | None = None  # enum 值写入的列名

    # 列重命名：{源列名: 目标列名}。日期列无需在此写，由 src_date_col 处理
    rename: dict = field(default_factory=dict)

    # 数据新鲜度阈值（天）。最新数据超过此天数即判"源端可能停更"。
    # 宏观类留足发布滞后余量（月度+季度）用 120；
    # 行情/快照类应设更小（如 15）。
    max_age_days: int = 120

    # 每日更新时的刷新间隔（天）。用于降低无谓请求：
    #   日频数据 = 1；月度宏观数据 = 7（每周查一次足够）
    update_every_days: int = 1

    # 可回补窗口（**交易日**天数）。源端只保留最近 N 个交易日数据时填写；0 = 无限制。
    # ⚠ 为什么必须显式登记：超窗口请求会**报错或静默返回空表**，
    #   若回补脚本不知道窗口，会浪费时间逐个试错、且把"窗口限制"
    #   误判为"断点已完成"（空数据也记断点）→ 历史永久缺口。
    #
    # ⚠ 单位是**交易日**，不是自然日（2026-09-19 统一口径）。
    #   源端语义即"最近 N 个交易日"（akshare 源码层硬校验，实测
    #   stock_zt_pool_zbgc_em / _dtgc_em 超出直接 raise
    #   "只能获取最近 30 个交易日的数据"）。
    #   ⚠ 历史教训：本字段曾被两处代码用**不同口径**解释——
    #     backfill 用 recent_trade_dates(n)（交易日），
    #     update/audit 用 Timestamp - Timedelta(days=n)（自然日），
    #     实测 30 天档下两者相差 9 个自然日（20260810 vs 20260819），
    #     且都偏离源端实际边界（20260820）。现已统一为交易日口径，
    #     **新增调用点必须用 recent_trade_dates()**，不得用 Timedelta。
    #
    # ⚠ 取值原则：宜**略宽于**源端实际窗口（宁大勿小）。
    #   填大了：多尝试几个必然失败的日期，但"越界即停"兜底，代价仅 1 次请求；
    #   填小了：永久丢失尚可补的历史（源端过期不候，不可再生）。
    #   实测参考：登记 20 天，源端实际只保留约 15 个交易日；登记 30 天，实际约 22 天。
    max_backfill_days: int = 0

    # 核心指标列（用于「数值健全性」的**强信号**判定：最新值为零即判损坏）。
    # 只对真正承载信号的列做此判定，避免把辅助字段的 0 值当损坏
    # （实测误报：涨停池的「炸板次数」零值 37%、「涨速」常数为 0，均属业务正常）。
    # 为空 = 对所有数值列判定（谨慎使用）。
    core_metric_cols: list = field(default_factory=list)

    # 强制转为字符串的列。用于"语义混杂"的列：
    # 实测 stock_market_activity_legu 的 value 列同时含
    # 计数(3937.0)、百分比字符串('75.41%')、时间戳('2026-09-18 15:00:00')，
    # 落盘时 pandas 无法统一类型 → 分区写入失败。
    # 统一转 str 可让落盘稳定（该表本就用于快照查看，不做数值运算）。
    force_str_cols: list = field(default_factory=list)

    # 该表**没有日期列**（如"所有城市清单""接口元数据表"）。
    # 置 True 时：跳过日期校验与归一化，按单一文件落盘、全列判重。
    # 实测用例：air_city_table（城市清单）、air_quality_watch_point（监测点表）。
    has_date: bool = True

    # 「已知源端停更」标记（2026-09-21 新增）。
    # 非空 = 该表源端已**确认停更**，freshness_report 会把它报为
    # 「已登记停更」而非泛泛的「陈旧」，避免与"真正新出现的断更"混在一起
    # —— 后者才是需要关注的（否则每次自检都刷 15 条已知项 = 狼来了）。
    known_stale: str = ""

    note: str = ""

    # ============================================================
    # v1.2 外盘接入新增字段（2026-10-11；ADR-13/14/15）
    # ============================================================
    # 清单来源（mode="list" 专用）："<库>:<表名>"，如 "master:hk_basic"。
    #   由 list 引擎解析为"读清单表 → 取标的列 → 变换"三步；
    #   缺省（None）= 退回 alt 库内清单表（us 语义：us_universe）。
    universe_from: str | None = None
    # 清单表中的标的列名 / 标的变换（universe_from 解析用）
    #   ⚠ 与下面 symbol_param 是**两个概念**：
    #   universe_col = 清单表里的列名（如 hk_basic 用 "ts_code"）；
    #   symbol_param = 拉取接口的参数名（akshare 惯例为 "symbol"）。
    universe_col: str = "symbol"
    universe_xform: str = ""  # "" | "strip_hk_suffix"（去 ".HK" 后缀）
    symbol_param: str = "symbol"  # 逐只拉取的接口参数名（mode="list"）
    # 落盘时注入的**标的列名**（固定 "symbol"，与 subset 声明一致）
    symbol_col: str = "symbol"
    # 参数是否为 **list 型**（DB-R11 §3；2026-10-30）。
    #   False（默认）= 既有语义：每次调用传**单值**（us_daily_raw/hk_daily 等依赖）。
    #   True = 该批标的**整体作为一个 list** 传给 symbol_param
    #          （如 futures_foreign_commodity_realtime(symbol=['A','B'])）。
    symbol_as_list: bool = False

    # 区间参数名（currency 类接口）：非空时由引擎按区间注入，
    #   例：("start_date", "end_date")；配合 mode="enum" 使用（R-19 隐式分页）。
    range_params: tuple = ()
    # 区间表的**建库起点**（"YYYYMMDD"；仅 range_params 非空时用）：
    #   建库按年分段（起点年 → 今年），**段内同区间**（摊薄映射请求）。
    #   ⚠ 格式必须 YYYYMMDD：接口内部按定长切片拼 URL（ISO 格式会静默返空）。
    range_start: str = ""

    # 轮转周期（天，仅 mode="list" 表）：每只按"最久未拉"轮转重拉；
    #   0 = 不轮转（一次性建库后不动，us 语义）。
    rotate_days: int = 0

    # 落盘前**强制转 float** 的列（源端 dtype 可能是 str，如港股 qfq_factor——
    #   akshare 返回字符串形态以避免精度丢失；不转则下游 `close × factor` 报错）。
    coerce_float_cols: list = field(default_factory=list)

    # 常量列注入（EE-FUND-12 新增，2026-10-21）。
    #   在归一化阶段**日期处理之后、枚举注入之前**执行（io.py normalize）。
    #   特殊值 "__TODAY__" → 运行日 "YYYYMMDD" 字符串；其他值原样写入。
    #   默认空 dict = 完全跳过，71 张现有表行为零变化（G-12G 验）。
    #   用例：esg_hz_rating 源端无 fetch_date，需注入以区分"抓取日 vs 评级基准日"。
    inject_const: dict = field(default_factory=dict)

    # 哨兵行剔除开关（OS-R1R2 新增，2026-10-23；R1R2-1）。
    #   True = io.normalize step 6 在落盘前剔除 date < "19900101" 的哨兵行 + 升序排序。
    #   False = 保持源端原样（含哨兵行），由下游 expand_qfq_factor 的 asof backward 处理。
    #
    #   ⚠ 为什么必须是 spec 级开关、不能按表名模糊匹配（R1R2-1 教训）：
    #      原 io.normalize 用 "表名含 qfq_factor" 匹配 → 同时破坏已上线的
    #      hk_qfq_factor（2,785 只全部有 1900-01-01 哨兵行，被 expand_qfq_factor
    #      依赖做 2004 上市首年的基准因子）。改为 spec 级后：
    #
    #        · hk_qfq_factor  → False（默认，哨兵行照常入库，行为零变化）
    #        · us_qfq_factor  → True（源 1970-01-01 哨兵在尾，需剔除）
    #
    #   严禁按表名模糊匹配（"qfq_factor" in spec.name 等）——这正是本次回归的根因。
    strip_sentinel: bool = False

    # ============================================================
    # v1.3 重复日期治理新增字段（REQ-20261210-01；2026-12-11）
    # ============================================================
    # 批内去重保留方向（**只作用于 io.normalize 第 5 步**）。
    #   "last"       = 现行为（源端重复行保留后行）；其余 93 张零变化
    #   "info_first" = 价格四列（open/high/low/close 中实际存在的列）非空数
    #                  多者优先、并列取首行；无价格列时回退 core_metric_cols，
    #                  仍无则取首行。
    # ⚠ 与跨批覆盖**语义不同**：跨批同日覆盖仍由
    #   common.parquet_store.merge_append 的 keep="last" 决定（新批修正值必须生效），
    #   编码不得把 dup_keep 传入 merge_append。
    dup_keep: str = "last"
    # open/high/low/close 全为空的行在落盘前丢弃（阻断源端空行回写、
    # 阻断空行覆盖本地有值行）。
    drop_empty_rows: bool = False
    # 写入后重读目标文件并断言 subset 唯一（仅 single 布局、subset 为列表、
    # 非 dry_run）；不唯一 → errors + ok=False → backfill 不 mark_done。
    assert_unique_key: bool = False

    @property
    def inject_date(self) -> bool:
        """是否需要在落盘时注入日期列（按日型接口）"""
        return self.src_date_col is None

    @property
    def is_snapshot(self) -> bool:
        """是否为「纯快照表」——接口完全没有日期维度，只能拿到"当前"数据。

        判据：需要注入日期（src_date_col is None）**且**接口不接受日期参数
              （date_param is None）。

        ⚠ 为什么必须区分（R1，2026-09-19 实证，属严重静默错误）：
          inject_date=True 的表其实分两类，命运完全相反：

            · **传参型**（zt_pool 族，date_param="date"）
              → 传日期能拿到**当日真值**；复核窗口（重拉最近 N 天）
                对它们是**有益**的，能修"断点已记但当日数据残缺"。

            · **纯快照型**（本属性 True：分时波指 9 张 + 赚钱效应 1 张）
              → 接口无论传什么日期都只返回**同一份当前快照**；
                复核窗口会把"今天的数据"逐行覆盖到最近 N 个历史日期上，
                造成**静默污染**（不报错、行数正常、日期正常，只有数值是错的）。

          实测证据：10 张这类表的 0916/0917/0918 三天数据逐行完全相同
                    （对照组 zt_pool 族三日各不相同）。

        ⚠ 衍生纪律：纯快照表**无法回补历史**，其注入日期必须等于"拉取时刻"
          所属的最近已收盘交易日；不允许由调用方指定任意历史日期。
        """
        return self.inject_date and self.date_param is None

    def n_requests(self) -> int:
        """本表首次建库的预估请求数"""
        return len(self.enum_values) if self.mode == "enum" else 1


# ============================================================
# P0 · 估值情绪锚（11 张 / 25 次请求）
#   once 5 张 + enum 4 张(gxl/below_net_asset/market_pe/market_pb/high_low)
#   + market_pe_kcb 1 张（科创版从 market_pe_lg 拆出）
# tushare 完全没有、本地库空白、可一次回补十余年历史
# 全部走乐咕乐股稳定域名（实测零风控问题；限速 10 次/分，30 次/分会 429）
# ============================================================
P0 = [
    # —— 无参一次型 ——
    # 注：以下均为**日频**数据，max_age_days 设 15（留足长假余量）；
    #     若超过 15 天没更新，说明日更链路断了，必须报警。
    # ⚠ REQ-20261210-04（2026-12-12）：判重键由全列 "*" 改为 ["date"]——
    #   ① 语义：同日只保留 1 行；同日冲突以**新批值**为准
    #      （跨批由 merge_append keep="last" 决定，不传 dup_keep）；
    #   ② 改键后失败模式从"同日两行（可见）"变"同日整行覆盖（静默）"，
    #      故必须同时落三条防线：
    #      · P0-2 保值：alt/sources.py::_load_existing_avg 回填历史
    #        「股债利差均线」（源端已删 peSpreadAverage），禁止删除/绕过；
    #      · P0-3(a) 空值不覆盖：drop_empty_rows + core_metric_cols（无 OHLC
    #        列时按核心两列判空，见 alt/io.py::_drop_all_empty_rows）；
    #      · P0-3(b) 改名停写：源端键近似改名 → SOURCE_INCOMPLETE 待人工裁定；
    #   ③ assert_unique_key：写入后重读断言 date 唯一（本单唯一日更主闸门；
    #      audit --dupes 对 subset 列表只报"提示"且 rc 恒 0，不能当闸门）。
    TableSpec(
        "ebs_lg",
        "stock_ebs_lg",
        "P0",
        "single",
        "date",
        src_date_col="日期",
        subset=["date"],
        mode="once",
        max_age_days=15,
        drop_empty_rows=True,
        core_metric_cols=["沪深300指数", "股债利差"],
        assert_unique_key=True,
        note="股债利差（2005至今）",
    ),
    TableSpec(
        "buffett_lg",
        "stock_buffett_index_lg",
        "P0",
        "single",
        "date",
        src_date_col="日期",
        subset="*",
        mode="once",
        max_age_days=15,
        note="巴菲特指标 总市值/GDP（2005至今）",
    ),
    TableSpec(
        "congestion_lg",
        "stock_a_congestion_lg",
        "P0",
        "single",
        "date",
        src_date_col="date",
        subset="*",
        mode="once",
        max_age_days=15,
        note="大盘拥挤度（2011至今）",
    ),
    TableSpec(
        "all_pb_lg",
        "stock_a_all_pb",
        "P0",
        "single",
        "date",
        src_date_col="date",
        subset="*",
        mode="once",
        max_age_days=45,
        note="全部A股等权重/中位数市净率（月频）",
    ),
    TableSpec(
        "ttm_lyr_lg",
        "stock_a_ttm_lyr",
        "P0",
        "single",
        "date",
        src_date_col="date",
        subset="*",
        mode="once",
        max_age_days=45,
        note="全部A股等权重/中位数市盈率（月频）",
    ),
    # —— 枚举型（枚举列参与判重）——
    TableSpec(
        "gxl_lg",
        "stock_a_gxl_lg",
        "P0",
        "single",
        "date",
        src_date_col="日期",
        subset=["date", "symbol"],
        mode="enum",
        enum_param="symbol",
        enum_col="symbol",
        max_age_days=15,
        enum_values=["上证A股", "深证A股", "创业板", "科创板"],
        note="A股股息率（4 类）",
    ),
    TableSpec(
        "below_net_asset",
        "stock_a_below_net_asset_statistics",
        "P0",
        "single",
        "date",
        src_date_col="date",
        subset=["date", "symbol"],
        mode="enum",
        enum_param="symbol",
        enum_col="symbol",
        max_age_days=15,
        enum_values=["全部A股", "沪深300", "上证50", "中证500"],
        note="破净股统计（4 类）",
    ),
    TableSpec(
        "market_pe_lg",
        "stock_market_pe_lg",
        "P0",
        "single",
        "date",
        src_date_col="日期",
        subset=["date", "symbol"],
        mode="enum",
        enum_param="symbol",
        enum_col="symbol",
        max_age_days=45,
        enum_values=["上证", "深证", "创业板"],
        note="主板市盈率（月频；科创版已拆至 market_pe_kcb——该组为日频且列不同）",
    ),
    # ⚠ 实测陷阱（2026-09-18）：stock_market_pe_lg 的 4 个枚举值返回结构不一致：
    #   上证/深证/创业板 → 月频，列为 ['日期','指数','平均市盈率']
    #   科创版         → 日频，列为 ['日期','总市值','市盈率']（无『平均市盈率』）
    #   混在一张表里会造成"同表不同频率"的下游陷阱，故单独成表。
    TableSpec(
        "market_pe_kcb",
        "stock_market_pe_lg",
        "P0",
        "single",
        "date",
        src_date_col="日期",
        subset="*",
        mode="once",
        max_age_days=15,
        params={"symbol": "科创版"},
        note="科创板市盈率（日频；科创板为奇点框架科技估值锚）",
    ),
    TableSpec(
        "market_pb_lg",
        "stock_market_pb_lg",
        "P0",
        "single",
        "date",
        src_date_col="日期",
        subset=["date", "symbol"],
        mode="enum",
        enum_param="symbol",
        enum_col="symbol",
        max_age_days=45,
        enum_values=["上证", "深证", "创业板", "科创版"],
        note="主板市净率（月频，4 类）",
    ),
    TableSpec(
        "high_low_stat",
        "stock_a_high_low_statistics",
        "P0",
        "single",
        "date",
        src_date_col="date",
        subset=["date", "symbol"],
        mode="enum",
        enum_param="symbol",
        enum_col="symbol",
        max_age_days=15,
        enum_values=["all", "sz50", "hs300", "zz500"],
        note="创新高新低股票数（4 类，仅近约2年）",
    ),
]

# ============================================================
# P1 · 波动率（QVIX 18 只 / tushare 完全没有）
# ============================================================
# ⚠ 实测（2026-09-18）QVIX 分两类结构，必须分开处理：
#   日频 9 只：列 ['date','open','high','low','close'] —— 有 date 列，直接归一化
#   分时 9 只：列 ['time','qvix'] —— time 是**时刻**(如 '9:30:00')而非日期！
#              仅返回当日 239 行，属**快照型**，需按日累积（无法回补历史）。
_QVIX_DAILY = [
    ("qvix_50etf", "index_option_50etf_qvix", "50ETF波指"),
    ("qvix_300etf", "index_option_300etf_qvix", "300ETF波指"),
    ("qvix_500etf", "index_option_500etf_qvix", "500ETF波指"),
    ("qvix_100etf", "index_option_100etf_qvix", "深证100ETF波指"),
    ("qvix_50index", "index_option_50index_qvix", "上证50股指波指"),
    ("qvix_300index", "index_option_300index_qvix", "中证300股指波指"),
    ("qvix_1000index", "index_option_1000index_qvix", "中证1000股指波指"),
    ("qvix_cyb", "index_option_cyb_qvix", "创业板波指"),
    ("qvix_kcb", "index_option_kcb_qvix", "科创板波指"),
]
_QVIX_MIN = [
    ("qvix_50etf_min", "index_option_50etf_min_qvix", "50ETF波指-分时"),
    ("qvix_300etf_min", "index_option_300etf_min_qvix", "300ETF波指-分时"),
    ("qvix_500etf_min", "index_option_500etf_min_qvix", "500ETF波指-分时"),
    ("qvix_100etf_min", "index_option_100etf_min_qvix", "深证100ETF波指-分时"),
    ("qvix_50index_min", "index_option_50index_min_qvix", "上证50股指波指-分时"),
    ("qvix_300index_min", "index_option_300index_min_qvix", "中证300股指波指-分时"),
    ("qvix_1000index_min", "index_option_1000index_min_qvix", "中证1000股指波指-分时"),
    ("qvix_cyb_min", "index_option_cyb_min_qvix", "创业板波指-分时"),
    ("qvix_kcb_min", "index_option_kcb_min_qvix", "科创板波指-分时"),
]
P1_QVIX = (
    # 日频：有 date 列，可一次性回补全历史（2015至今）
    # ⚠ 实测（2026-09-18）9 只日频 QVIX 中，**股指类 3 只数值已损坏**：
    #   qvix_50index / qvix_300index / qvix_1000index
    #   → 数据稀疏（731~1460 非空 / 2816 行）、含 0.0、**最新连续 3 个交易日 close 全为 0.0**
    #   → 同期 ETF 类（qvix_50etf 等 6 只）完全正常（0 零值、最新 14~36）
    #   处置：保留落盘（历史段仍可用），但在 note 中标注，
    #         且校验工具的「数值健全性」检测会每次报警。
    # ⚠ REQ-20261208-02（2026-12-09）：源端 k.csv 自 2026-11-19 08:50（北京）冻结，
    #   最后有效 20261118，20261119 为空桩；取数改由 alt/sources.py 做 HEAD 冻结
    #   预检（>3 天抛 SOURCE_FROZEN），此处登记 known_stale 使新鲜度报「已登记停更」；
    #   恢复日需清除本标记（清单见需求 03-路线图 §十 O-2）。
    # ⚠ REQ-20261210-01（2026-12-11）：9 张日频表历史存在 1–5 个重复 date
    #   （20260914/20260922/20261019/20261023/20261102，共 30 个「表×日期」/60 行，
    #   全部为值冲突）。三类根因（`subset="*"` 只是「允许同日两行共存」的使能条件）：
    #     ① 源端 k.csv 自身同日两条、值不同（20261102，第二条实为 11-04 日线）；
    #     ② 源端先空行、后补值（20261019 / 20261023，源端现仅一行）；
    #     ③ 历史解析错位行（20260914 / 20260922：列错位、high<low、close 缺失）。
    #   治理口径：
    #     · subset="*" → ["date"]：判重键改为日期，同日不再追加第二行；
    #     · dup_keep="info_first"：**批内**去重保留价格四列信息量较大的行，
    #       并列取首行——禁止按「较新/mtime/行号靠后」判定（20261102 的反例：
    #       行号靠后的那行实为 11-04 日线）；**跨批**覆盖仍由 merge_append 的
    #       keep="last" 决定，二者语义不同、不可混用；
    #     · drop_empty_rows=True：阻断源端 20261119 空桩回写、阻断空行覆盖有值行；
    #     · assert_unique_key=True：写入后重读断言 date 唯一（主闸门）。
    #   历史 30 条逐日裁定与删除回执见
    #   docs/需求过程/20261210-qvix日频重复日期/03-路线图.md §3.7 与 M3 清理回执。
    #   源端恢复日需清除 known_stale（OBS-20261210-01）。
    [
        TableSpec(
            n,
            f,
            "P1",
            "single",
            "date",
            src_date_col="date",
            subset=["date"],
            mode="once",
            max_age_days=15,
            core_metric_cols=["close"],
            dup_keep="info_first",
            drop_empty_rows=True,
            assert_unique_key=True,
            note=note
            + (
                "【⚠数值已损坏·最新为0，不可用于当期】"
                if n in ("qvix_50index", "qvix_300index", "qvix_1000index")
                else "（日频，可回补）"
            ),
            known_stale=(
                "源端 k.csv 自 2026-11-19 08:50（北京）冻结（Last-Modified "
                "2026-11-19 00:50 UTC）；库内最后有效 20261118；20261119 为空桩"
                "（清理状态见回执）；恢复日需清除本标记"
            ),
        )
        for n, f, note in _QVIX_DAILY
    ]
    # 分时：**快照型**，time 为时刻，需按日累积
    # ⚠ REQ-20261204-01（2026-12-04 探针）：`qvix_100etf_min` 的源端
    #   vix100.csv 已确认冻结（Last-Modified 停在 2026-11-19 07:01 UTC），
    #   且含 `#NUM!` 非数值单元格（pandas 3.0.3 推断 str dtype → akshare
    #   原地赋值 TypeError）。取数改由 alt/sources.py 本地适配，冻结即抛
    #   SOURCE_FROZEN、禁止写入当日快照；此处登记 known_stale，使新鲜度
    #   自检报「已登记停更」而非泛泛「陈旧」。REQ-20261207-02 复核：其余
    #   8 张分时表源端同窗口冻结（2026-11-19 15:00–15:01 北京），现 9 张
    #   分时表统一走冻结/日期/时刻门槛，并均登记 known_stale。
    + [
        TableSpec(
            n,
            f,
            "P1",
            "by_year",
            "trade_date",
            src_date_col=None,
            date_param=None,
            max_age_days=15,
            core_metric_cols=["qvix"],
            subset=["trade_date", "time"],
            mode="once",
            note=note + "（分时快照，须日更累积）",
            known_stale=(
                "源端 vix100.csv 自 2026-11-19 起冻结（Last-Modified "
                "2026-11-19 07:01 UTC，2026-12-04 探针确认）；分时快照不可回补，"
                "20261118–20261207 为永久缺口"
                if n == "qvix_100etf_min"
                else (
                    "源端 vix*.csv 同于 2026-11-19 15:00–15:01（北京）冻结"
                    "（2026-12-07 复核）；分时快照不可回补，20261119–20261207 为永久缺口"
                    "（20261123 起为重复快照，已于 2026-12-08 清理）"
                )
            ),
        )
        for n, f, note in _QVIX_MIN
    ]
)

# 9 张 qvix 日频表名（**唯一清单**）：audit --dup-date 的默认范围与测试
# 复用此处，禁止各自再写一份（REQ-20261210-01 §3.4）。
QVIX_DAILY_NAMES = tuple(n for n, _, _ in _QVIX_DAILY)

# ============================================================
# P1 · 海外宏观（tushare 最大空白区）
# ============================================================
# ⚠ 实测（2026-09-18）海外宏观有**两种数据源结构**，列名完全不同：
#   结构 A（金十/新浪系）：['商品','日期','今值','预测值','前值'] → src_date_col='日期'
#   结构 B（东财系）：    ['时间','前值','现值','发布日期']     → src_date_col='发布日期'
#       其中 '时间' 是中文月份文本（如 '2026年09月'），真正日期在 '发布日期'。
#       故重命名为 period 予以保留，两列都可用（period 看归属期，发布日期防未来函数）。
_MACRO_A = [
    # ⚠⚠ 重要实测发现（2026-09-18）：下列「金十系」接口**源端已停更约 1 年**
    #      所有抽样函数最新数据均停在 2025-08~2025-10（当期 2026-09）。
    #      接口可调用、结构正常、格式对 —— 但数据是陈旧的，**不可用于当期判断**。
    #      处置：保留（有 1970 年至今的长历史，可做历史研究），
    #            但 max_age_days 设小以在每次校验时自动报警；
    #            当期分析请改用下节的东财系替代源。
    ("macro_usa_cpi", "macro_usa_cpi_monthly", "美国CPI月率"),
    ("macro_usa_core_cpi", "macro_usa_core_cpi_monthly", "美国核心CPI月率"),
    ("macro_usa_gdp", "macro_usa_gdp_monthly", "美国GDP月率"),
    ("macro_usa_unemp", "macro_usa_unemployment_rate", "美国失业率"),
    ("macro_usa_non_farm", "macro_usa_non_farm", "美国非农就业"),
    ("macro_usa_ppi", "macro_usa_ppi", "美国PPI"),
    ("macro_usa_adp", "macro_usa_adp_employment", "美国ADP就业"),
    ("macro_bank_usa", "macro_bank_usa_interest_rate", "美联储利率决议"),
    ("macro_bank_euro", "macro_bank_euro_interest_rate", "欧洲央行利率决议"),
    ("macro_bank_uk", "macro_bank_english_interest_rate", "英国央行利率决议"),
    ("macro_bank_japan", "macro_bank_japan_interest_rate", "日本央行利率决议"),
    ("macro_bank_australia", "macro_bank_australia_interest_rate", "澳联储利率决议"),
    ("macro_bank_swiss", "macro_bank_switzerland_interest_rate", "瑞士央行利率决议"),
    ("macro_euro_cpi", "macro_euro_cpi_yoy", "欧元区CPI年率"),
]
# ⚠ 东财系美国宏观（**新鲜源**，实测到 2026-09-01）——
#   美国宏观在 akshare 上有两条渠道，命运相反：
#     金十系：历史长（1970 起），但已停更 1 年
#     东财系：仅 2008 起，但**当期可用**
_MACRO_US_EM = [
    ("macro_usa_cpi_yoy_em", "macro_usa_cpi_yoy", "美国CPI年率（东财）"),
]
_MACRO_B = [
    ("macro_uk_cpi", "macro_uk_cpi_yearly", "英国CPI年率"),
    ("macro_jp_cpi", "macro_japan_cpi_yearly", "日本CPI年率"),
    ("macro_de_cpi", "macro_germany_cpi_yearly", "德国CPI年率"),
    ("macro_ca_cpi", "macro_canada_cpi_yearly", "加拿大CPI年率"),
    ("macro_au_cpi", "macro_australia_cpi_yearly", "澳大利亚CPI年率"),
    ("macro_uk_gdp", "macro_uk_gdp_yearly", "英国GDP年率"),
    ("macro_de_gdp", "macro_germany_gdp", "德国GDP"),
    ("macro_ca_gdp", "macro_canada_gdp_monthly", "加拿大GDP月率"),
    ("macro_uk_unemp", "macro_uk_unemployment_rate", "英国失业率"),
    ("macro_jp_unemp", "macro_japan_unemployment_rate", "日本失业率"),
    ("macro_ca_unemp", "macro_canada_unemployment_rate", "加拿大失业率"),
    ("macro_au_unemp", "macro_australia_unemployment_rate", "澳大利亚失业率"),
]

# ⚠ 已弃用表登记（不静默丢弃，留痕说明原因）
DROPPED = [
    {
        "name": "macro_ch_cpi",
        "func": "macro_swiss_cpi_yearly",
        "reason": "数据源不完整：仅 20 行季度数据，且 20 行中 7 行缺发布日期"
        "（2007-2013 段全为 NaT），日期无法可靠归一化；"
        "瑞士季度 CPI 对 A 股策略价值极低。",
        "evidence": "2026-09-18 实测：发布日期非空 13/20（65%），低于 80% 可解析阈值",
    },
]

# ⚠ 已知数据质量问题登记（表已建但数据不可用于当期，留痕备查）
KNOWN_ISSUES = [
    {
        "name": "qvix_*_index（股指波指 3 只）= qvix_50index / qvix_300index / qvix_1000index",
        "kind": "数值损坏",
        "detail": "数据稀疏 + 含 0.0 + 最新连续 3 个交易日 close 全为 0.0；同期 ETF 类波指完全正常",
        "impact": "不可用于当期波动率判断；历史段（2015~2025-09）仍可用",
        "detect": "alt/verify_spec.py 的「数值健全性」检测会报警",
    },
    {
        "name": "金十系美国/欧洲宏观 14 张（macro_usa_* / macro_bank_* / macro_euro_cpi）",
        "kind": "源端停更",
        "detail": "接口可调用、结构正常，但最新数据停在 2025-08~10（陈旧约 1 年）",
        "impact": "历史研究可用；当期分析须改用东财系替代源（已补 macro_usa_cpi_yoy_em）",
        "detect": "alt/verify_spec.py 的「数据新鲜度」检测会报警（阈值 45 天）",
    },
    {
        "name": "ebs_lg（股债利差均线列）",
        "kind": "源端字段删除",
        "detail": "legulegu equity-bond-spread 返回 JSON 已无 peSpreadAverage"
        "（2026-12-04 探针键集：close/code/date/dvSpread/dvTtmSpread/peSpread）；"
        "alt/sources.py 本地适配保留历史列、新行置 NaN"
        "。REQ-20261210-04 起判重键由全列改 date：历史均线仅靠 sources.py 回填"
        "保值（禁止删除），源端键近似改名 → SOURCE_INCOMPLETE 停写待裁",
        "impact": "股债利差均线自 2026-12-01 起不再更新（历史至 2026-11-30 仍可用）；"
        "沪深300指数/股债利差正常日更",
        "detect": "alt.update 单次运行首次命中时输出 [提示] 告警；改名分支抛 SOURCE_INCOMPLETE",
    },
    {
        "name": "qvix_100etf_min（深证100ETF波指-分时）",
        "kind": "源端停更（文件冻结）",
        "detail": "vix100.csv 的 Last-Modified 停在 2026-11-19 07:01 UTC"
        "（2026-12-04 探针），且正文含 #NUM! 非数值单元格；分时快照不可回补",
        "impact": "20261118–20261207 为永久缺口（截至 2026-12-07）；"
        "库内止于 20261117，不可用于当期",
        "detect": "alt/sources.py 抛 SOURCE_FROZEN；spec.known_stale 使新鲜度报「已登记停更」",
    },
    {
        "name": "qvix 日频 9 张（qvix_50etf / qvix_300etf / qvix_500etf / qvix_100etf / "
        "qvix_50index / qvix_300index / qvix_1000index / qvix_cyb / qvix_kcb）",
        "kind": "源端停更（k.csv 冻结）",
        "detail": "k.csv 的 Last-Modified 停在 2026-11-19 00:50 UTC（北京 08:50）；"
        "库内最后有效 20261118，20261119 为空桩（全 NaN，预检上线后清理）；"
        "此前 step4 持续 added=0 但仍报 OK",
        "impact": "冻结期不可用于当期（截至 2026-12-09，距今约 20 天）；历史段可用",
        "detect": "alt/sources.py 抛 SOURCE_FROZEN（k.csv HEAD 预检）；"
        "step4 失败明细逐表列示；spec.known_stale 使新鲜度报「已登记停更」",
    },
]

P1_MACRO = (
    # 金十系（历史长、但已停更 1 年；max_age_days 调小以自动报警）
    [
        TableSpec(
            n,
            f,
            "P1",
            "single",
            "date",
            src_date_col="日期",
            subset="*",
            mode="once",
            max_age_days=45,
            update_every_days=7,
            note=note + "【金十源·已陈旧】",
            known_stale="金十系源端已停更（实测停于 2025-08~10；接口可调、"
            "结构正常，仅数据陈旧，当期用东财系替代）",
        )
        for n, f, note in _MACRO_A
    ]
    # 东财系美国（新鲜）—— 实测为结构B（['时间','发布日期','现值','前值']）
    + [
        TableSpec(
            n,
            f,
            "P1",
            "single",
            "date",
            src_date_col="发布日期",
            subset="*",
            mode="once",
            rename={"时间": "period"},
            max_age_days=45,
            update_every_days=7,
            note=note,
        )
        for n, f, note in _MACRO_US_EM
    ]
    # 东财系其他国家（新鲜）
    # ⚠ macro_uk_gdp 是**年频发布**（每年 3 月发上一年 Q4，实测 17 行至 2025Q4），
    #   用组内统一的 120 天阈值会**误报「陈旧」**（实测 175 天）→ 单独放宽到 400 天。
    + [
        TableSpec(
            n,
            f,
            "P1",
            "single",
            "date",
            src_date_col="发布日期",
            subset="*",
            mode="once",
            rename={"时间": "period"},
            max_age_days=(400 if n == "macro_uk_gdp" else 120),
            update_every_days=7,
            note=note,
        )
        for n, f, note in _MACRO_B
    ]
    # 中国 CPI（国家统计局口径）—— 2026-09-21 新增
    # ⚠ 为什么单列而非并入 _MACRO_B：
    #   ① 日期列名是『月份』（_MACRO_B 用的是『发布日期』）；
    #   ② 日期格式是 '2026年08月份'，`pd.to_datetime` **无法解析**
    #      （实测 0/224 全为 NaT）→ 已为它扩展
    #      `config_alt.normalize_date_series` 的中文年月分支；
    #   ③ 数据含全国/城市/农村 × 当月·同比·环比·累计，是**宽表**（非『今值/预测值/前值』）。
    # ⚠ 为什么选它而非金十系 `macro_china_cpi_monthly` / `_yearly`：
    #   金十系两接口**已停更于 2025-09**（与 KNOWN_ISSUES 记录的「金十系已陈旧 1 年」一致），
    #   而本接口**新到 2026-08**（实测）。
    # ⚠ 命名说明：与既有 `macro_{地区}_cpi` 规律的地区码保持一致用 `cn`；
    #   注意 DROPPED 里的 `macro_ch_cpi` 是**瑞士** CPI（当年命名有误导），两者无关。
    + [
        TableSpec(
            "macro_cn_cpi",
            "macro_china_cpi",
            "P1",
            "single",
            "date",
            src_date_col="月份",
            subset="*",
            mode="once",
            max_age_days=120,
            update_every_days=7,
            note="中国CPI(国家统计局口径): 全国/城市/农村 × 当月·同比·环比·累计",
        )
    ]
)

P1 = P1_QVIX + P1_MACRO

# ============================================================
# P3 · 快照累积（按日型，历史不可回补，须尽快开工）
# 全部走 push2ex 稳定域名；数据不含日期列，需注入
# ============================================================
P3 = [
    # 赚钱效应（无日期参数，但数据无日期列 → 仅注入）
    TableSpec(
        "market_activity",
        "stock_market_activity_legu",
        "P3",
        "by_year",
        "trade_date",
        src_date_col=None,
        date_param=None,
        max_age_days=15,
        max_backfill_days=0,
        subset=["trade_date", "item"],
        mode="once",
        force_str_cols=["value"],
        note="赚钱效应（快照，须日更积累）",
    ),
    # 涨停族（接口接受 date 参数，数据无日期列 → 传参 + 注入）
    # ⚠ 实测（2026-09-18）保留窗口：
    #   zt_pool / _previous / _strong / _sub_new：无硬校验，但源端只留约 2~3 周
    #     （实测 20260814 返回 0 行；20260915 返回 32 行）
    #   zt_pool_zbgc / _dtgc：akshare **源码层硬校验 30 天**，超出直接 raise
    #   → 故这几张表**必须日更**，否则历史永久缺口
    TableSpec(
        "zt_pool",
        "stock_zt_pool_em",
        "P3",
        "by_year",
        "trade_date",
        src_date_col=None,
        date_param="date",
        max_age_days=15,
        max_backfill_days=20,
        core_metric_cols=["涨跌幅"],
        subset=["trade_date", "代码"],
        mode="once",
        note="涨停股池【源端仅留约2~3周，须日更】",
    ),
    TableSpec(
        "zt_pool_previous",
        "stock_zt_pool_previous_em",
        "P3",
        "by_year",
        "trade_date",
        src_date_col=None,
        date_param="date",
        max_age_days=15,
        max_backfill_days=20,
        core_metric_cols=["涨跌幅"],
        subset=["trade_date", "代码"],
        mode="once",
        note="昨日涨停股池【源端仅留约2~3周，须日更】",
    ),
    TableSpec(
        "zt_pool_strong",
        "stock_zt_pool_strong_em",
        "P3",
        "by_year",
        "trade_date",
        src_date_col=None,
        date_param="date",
        max_age_days=15,
        max_backfill_days=20,
        core_metric_cols=["涨跌幅"],
        subset=["trade_date", "代码"],
        mode="once",
        note="强势股池【源端仅留约2~3周，须日更】",
    ),
    TableSpec(
        "zt_pool_sub_new",
        "stock_zt_pool_sub_new_em",
        "P3",
        "by_year",
        "trade_date",
        src_date_col=None,
        date_param="date",
        max_age_days=15,
        max_backfill_days=20,
        core_metric_cols=["涨跌幅"],
        subset=["trade_date", "代码"],
        mode="once",
        note="次新股池【源端仅留约2~3周，须日更】",
    ),
    TableSpec(
        "zt_pool_zbgc",
        "stock_zt_pool_zbgc_em",
        "P3",
        "by_year",
        "trade_date",
        src_date_col=None,
        date_param="date",
        max_age_days=15,
        max_backfill_days=30,
        core_metric_cols=["涨跌幅"],
        subset=["trade_date", "代码"],
        mode="once",
        note="炸板股池【源码硬校验30天，超出报错】",
    ),
    TableSpec(
        "zt_pool_dtgc",
        "stock_zt_pool_dtgc_em",
        "P3",
        "by_year",
        "trade_date",
        src_date_col=None,
        date_param="date",
        max_age_days=15,
        max_backfill_days=30,
        core_metric_cols=["涨跌幅"],
        subset=["trade_date", "代码"],
        mode="once",
        note="跌停股池【源码硬校验30天；弱市日可能为空属正常】",
    ),
    # 华证 ESG 评级（EE-FUND-12 新增，2026-10-21）
    # ⚠ 接口实测：akshare.stock_esg_hz_sina() 无参 → 一次返回 6,392 行全量
    #   （审查方 §49 对签名的描述「p/num 两参」有误，实际无参）。
    #   列: ['日期','股票代码','交易市场','股票名称','ESG评分','ESG等级',
    #        '环境','环境等级','社会','社会等级','公司治理','公司治理等级']
    #   源无历史接口、无日期参数 → rating_date 由 '日期' 归一化（单一值），
    #   fetch_date 由 inject_const 注入（__TODAY__），两列分离避免新浪滞后
    #   造成"同一期被记成两期"。
    TableSpec(
        "esg_hz_rating",
        "stock_esg_hz_sina",
        "P3",
        "single",
        "rating_date",
        src_date_col="日期",
        subset=["rating_date", "symbol"],
        mode="once",
        max_age_days=210,
        update_every_days=90,
        max_backfill_days=0,
        rename={
            "股票代码": "symbol",
            "股票名称": "name",
            "交易市场": "market",
            "ESG评分": "esg_score",
            "ESG等级": "esg_grade",
            "环境": "e_score",
            "环境等级": "e_grade",
            "社会": "s_score",
            "社会等级": "s_grade",
            "公司治理": "g_score",
            "公司治理等级": "g_grade",
        },
        inject_const={"fetch_date": "__TODAY__"},
        note="华证ESG评级（季度快照；评级日滞后约2.5月；源无历史接口，历史须自建；"
        "max_age_days=210：按季度更新+源滞后82天推演，峰值 age≈172，留38天缓冲；"
        "若实测为半年更，上调300）",
    ),
]

# ============================================================
# 汇总索引
# ============================================================
# ============================================================
# P4 · 美股（akshare 前复权）— 2026-09-21 新增
# ============================================================
# 背景与关键决策（实测得来，勿改）:
#   ① **复权问题（决定性）**: akshare stock_us_daily 默认返回**未复权**价格，
#      实测 AAPL 2020-08-31(4:1) 出现 -74.2% 断崖、NVDA 2024-06-10(10:1) -89.9%
#      → 直接用于技术分析会全线失真。**必须传 adjust="qfq"**（实测 119.33→123.56
#      即 +3.5%，已前复权；耗时不变约 0.29s/只）。
#   ② **无增量接口**: stock_us_daily 只能拉全历史，无按日期增量参数
#      ⇒ 日更 = 重拉全部 18,163 只 ≈ 41 分钟/天，且见 ③ ⇒ **不做日更**。
#   ③ **前复权基准会漂移（最易忽略）**: 前复权以"最新价"为基准回推，**每次新拆股/
#      分红都会改写全部历史** ⇒ 不能用"增量追加"（老数据旧基准、新数据新基准，
#      混存会前后不一致且不报错）⇒ **必须整表重建**（定期全量，非日更）。
#   ④ **生存者偏差**: 清单取自"当前在市快照"，已退市/被并购标的不在清单
#      ⇒ 长期历史回测会系统性高估，此偏差**建库即固化、不可事后修复**。
#   ⑤ **模式 mode="list"**: 本组为"按标的列表逐只拉"，alt 原有 once/enum
#      两种模式都表达不了 ⇒ 新增 list 模式，**由 alt/us_backfill.py 专门处理**；
#      backfill.py / update.py 已显式跳过该模式（避免被当 once 无参调用而报错）。
#   ⑥ 已知数据质量瑕疵（akshare 官方文档自承）: CIEN 复权因子错误；
#      AI 新股未发生复权却返回复权因子。使用该两标的时需留意。
P4 = [
    # —— 标的全市场清单（元数据，清单元数据无日期列）——
    TableSpec(
        "us_universe",
        "stock_us_spot",
        "P4",
        "single",
        "date",
        has_date=False,
        subset="*",
        mode="list",
        max_age_days=15,
        note="美股标的全市场清单(18,163只): symbol/英文名/中文名/行业/交易所/市值/PE; "
        "⚠ 快照型(每次重建)",
    ),
    # —— §125 RE2-2：美股日线**衍生清单（B 口径 · 18,052 只 · 冻结语义）**——
    #   口径裁定（老大 2026-10-24）：B = us_daily_qfq 全历史各年分区出现过的唯一 symbol
    #     · 含 5,523 只已退市/停牌（**必须含**，否则生存者偏差）
    #     · 排除 111 只从未有行情的空壳；幽灵码 0（已验证 B ⊂ C）
    #   ⚠ **冻结语义**：本清单不随日更/轮转自动变化；需更新须单独派单重生成并重新冻结，
    #     否则"清单漂移"会让已落盘分区不可复现。
    #   ⚠ func 故意写成派生标记 `derived:<源表>`（不是 akshare 函数名）——
    #     任何误对该表跑 list_backfill/oversize_fetch 都会在 `getattr(ak, func)` 处
    #     立即失败并**零写入**，避免把行情写进清单表污染 universe。
    TableSpec(
        "us_daily_universe",
        "derived:us_daily_raw",
        "P4",
        "single",
        "first_date",
        has_date=True,
        src_date_col="first_date",
        subset=["symbol"],
        mode="list",
        universe_from="",
        max_age_days=365,
        inject_const={"as_of": "__TODAY__"},
        note="美股日线衍生清单（§125 裁定 B 口径）：symbol/first_date/last_date/as_of; "
        "18,052 只 = us_daily_raw 全历史唯一 symbol（含 5,523 已退市）; "
        "§159 R10-C2 解耦：派生源由 us_daily_qfq 改为 us_daily_raw（前者已废弃）；"
        "⚠ 冻结清单，禁自动刷新; ⚠ 派生表，禁对其取数",
    ),
    # —— 美股日线（前复权）——
    TableSpec(
        "us_daily_qfq",
        "stock_us_daily",
        "P4",
        "by_year",
        "date",
        src_date_col="date",
        subset=["symbol", "date"],
        mode="list",
        max_age_days=5,
        # §159 R10-C5 / §158 R9-1：30 → 0
        # rotate_days=0：本表已废弃（源端 qfq 算法错误，§150）；置 0 使 update 走 skip，防每日误更新
        rotate_days=0,
        params={"adjust": "qfq"},
        universe_from="us_universe",
        note="美股日线【前复权 adjust=qfq】; ⚠ 已废弃（§159 R10-C）：源端算法为「减绝对额 C」"
        "非标准前复权、本地无法清洗 ⇒ 只能重算；`alt_backfill` 已加废弃守卫、数据已归档; "
        "⚠ 前复权基准随新拆股漂移 ⇒ 只可整表重建、不可增量追加; "
        "⚠ 数据为美股 T-1（美股收盘=北京次日凌晨）",
    ),
    # —— v1.4 外盘扩容 OS-R3（2026-10-23）：美股双表（移植港股双表策略）——
    # 关键设计（复用港股 ADR-13 结论）：
    #   ① 不复权价 us_daily_raw + 事件级因子 us_qfq_factor（拒绝存前复权价）
    #   ② 复权展开唯一入口 alt.reader.expand_qfq_factor()
    #   ③ stock_us_daily 无日期增量参数 ⇒ 只能整表重建；§188 R16 缩宇宙后按 rotate_days=2 轮转（回到日更）
    #   ④ 新浪域名（finance.sina.com.cn），已有 sina 档位 20/分
    TableSpec(
        "us_daily_raw",
        "stock_us_daily",
        "P4_US_DAILY",
        "by_year",
        "date",
        src_date_col="date",
        subset=["symbol", "date"],
        mode="list",
        universe_from="us_large_cap",
        max_age_days=5,
        # rotate_days=2：500 只 / 2 天轮一遍（250 只/天，两表合计 ≈37.5 分钟）
        rotate_days=2,
        params={"adjust": ""},
        coerce_float_cols=["open", "high", "low", "close", "volume"],
        inject_const={"src": "sina", "as_of": "__TODAY__"},
        note="美股不复权日线 adjust=''; 逐只拉; "
        "§188 R16：universe 缩至 us_large_cap（500 只，从 us_fina_ind 按美元营收前 500 派生）；"
        "rotate_days=2（250 只/天，2 天轮一遍）; "
        "⚠ 与 us_daily_qfq 并存：存不复权价 + 事件级因子（同港股双表策略）; "
        "⚠ 美股 T-1（美股收盘=北京次日凌晨）",
    ),
    TableSpec(
        "us_qfq_factor",
        "stock_us_daily",
        "P4_US_DAILY",
        "single",
        "date",
        src_date_col="date",
        subset=["symbol", "date"],
        mode="list",
        universe_from="us_large_cap",
        max_age_days=90,
        # rotate_days=2：500 只 / 2 天轮一遍（250 只/天，两表合计 ≈37.5 分钟）
        rotate_days=2,
        params={"adjust": "qfq-factor"},
        coerce_float_cols=["qfq_factor", "adjust"],
        strip_sentinel=False,  # ⚠ §98 E-R3 改回 False（与 hk_qfq_factor 一致）
        # 哨兵不是垃圾行——它是"首个公司行动之前所有日期的基准因子"（如 AAPL 19700101 qfq_factor=0.004464285714）
        # 上轮错判：date < "19900101" 一刀切把 1 哨兵 + 12 真实公司行动全删 → close_qfq ≡ close
        inject_const={"src": "sina", "as_of": "__TODAY__"},
        note="美股事件级复权因子 adjust='qfq-factor'; 逐只拉; "
        "§188 R16：universe 缩至 us_large_cap（500 只，从 us_fina_ind 按美元营收前 500 派生）；"
        "rotate_days=2（250 只/天，2 天轮一遍）; "
        "⚠ layout=single（同港股 hk_qfq_factor；事件级因子按年分区会拆散同标的因子）; "
        "⚠ strip_sentinel=False：保留 1970-01-01 哨兵行（真实基准因子）+ 所有公司行动； "
        "⚠ 复权展开唯一入口 alt.reader.expand_us_qfq_factor()",
    ),
    # —— v1.5 R-4（§159 R10-A1，2026-10-27）：美股财报两表 ——
    # 参数口径（实测 AAPL，勿改）：
    #   us_fina_ind : stock_financial_us_analysis_indicator_em(symbol="AAPL", indicator="年报")
    #                 返回 26 行 × 49 列（宽表，一行一个报告期）
    #   us_report   : stock_financial_us_report_em(stock="AAPL", symbol="资产负债表", indicator="年报")
    #                 ⚠ 形参 symbol 是【报表类型】不是市场代码；返回 735 行 × 9 列（长表）
    # 报表类型枚举固定三种：「资产负债表」/「综合损益表」（**不是"利润表"**）/「现金流量表」
    TableSpec(
        "us_fina_ind",
        "stock_financial_us_analysis_indicator_em",
        "P4_US_FINA",
        "by_year",
        "date",
        src_date_col="REPORT_DATE",
        subset=["symbol", "date"],
        mode="list",
        universe_from="us_universe",
        symbol_param="symbol",
        symbol_col="symbol",
        params={"indicator": "年报"},
        max_age_days=120,
        rotate_days=90,
        coerce_float_cols=[
            "OPERATE_INCOME",
            "GROSS_PROFIT",
            "PARENT_HOLDER_NETPROFIT",
            "BASIC_EPS",
            "DILUTED_EPS",
            "ROE_AVG",
            "ROA",
            "GROSS_PROFIT_RATIO",
            "NET_PROFIT_RATIO",
        ],
        inject_const={"src": "datacenter", "as_of": "__TODAY__"},
        note="美股财务分析指标（年报，49 列宽表；逐只拉; "
        "⚠ 源端 REPORT_DATE 为报告期，非公告日; ⚠ 负值多为合理负（营收同比/净利/EPS/ROE）; "
        "§204 R10-6：rotate_days 30→90（97.7% 返空——606 只里 592 只空，"
        "40 分钟只拿 58 行）；max_age_days 保持 120 ≥ rotate_days（否则每轮自判 stale）",
    ),
    # —— §166 R12-1：拆成三张物理表（原 us_report 单表在 list 引擎下**必错**：
    #    fetch_one 会把 symbol_param 指向的参数覆盖掉，而报表述表类型只能走 `symbol`
    #    形参 ⇒ 不拆则恒拉默认「资产负债表」= 只拉 1/3）——
    #    关键：symbol_param="stock"（市场代码）与 params.symbol（报表类型）**分工**
    TableSpec(
        "us_report_balance",
        "stock_financial_us_report_em",
        "P4_US_REPORT",
        "by_year",
        "date",
        src_date_col="REPORT_DATE",
        subset=["symbol", "date", "item_name"],
        mode="list",
        symbol_param="stock",  # ← 关键：防覆盖 params 里的 symbol
        symbol_col="SECURITY_CODE",
        rename={"SECURITY_CODE": "symbol", "ITEM_NAME": "item_name", "AMOUNT": "amount"},
        universe_from="us_large_cap",
        universe_col="symbol",
        params={"symbol": "资产负债表", "indicator": "年报"},
        rotate_days=30,
        max_age_days=120,
        coerce_float_cols=["amount"],
        inject_const={"src": "datacenter", "as_of": "__TODAY__"},
        note="§166 R12-1：三表拆分之一（资产负债表）；symbol_param='stock' 防覆盖报表类型；"
        "值列 AMOUNT→amount；清单来自 us_fina_ind 命中名单（非 universe 直取）; "
        "§204 R10-7：名单由 us_fina_ind（4,642 只，含大量无语料标的）收敛为 "
        "us_large_cap（500 只），生效日 2026-10-29（三表同改）",
    ),
    TableSpec(
        "us_report_income",
        "stock_financial_us_report_em",
        "P4_US_REPORT",
        "by_year",
        "date",
        src_date_col="REPORT_DATE",
        subset=["symbol", "date", "item_name"],
        mode="list",
        symbol_param="stock",
        symbol_col="SECURITY_CODE",
        rename={"SECURITY_CODE": "symbol", "ITEM_NAME": "item_name", "AMOUNT": "amount"},
        universe_from="us_large_cap",
        universe_col="symbol",
        params={"symbol": "综合损益表", "indicator": "年报"},
        rotate_days=30,
        max_age_days=120,
        coerce_float_cols=["amount"],
        inject_const={"src": "datacenter", "as_of": "__TODAY__"},
        note="§166 R12-1：三表拆分之一（综合损益表，**不是『利润表』**）；"
        "symbol_param='stock' 防覆盖报表类型；值列 AMOUNT→amount; "
        "§204 R10-7：名单收敛为 us_large_cap（500 只），2026-10-29 生效（三表同改）",
    ),
    TableSpec(
        "us_report_cashflow",
        "stock_financial_us_report_em",
        "P4_US_REPORT",
        "by_year",
        "date",
        src_date_col="REPORT_DATE",
        subset=["symbol", "date", "item_name"],
        mode="list",
        symbol_param="stock",
        symbol_col="SECURITY_CODE",
        rename={"SECURITY_CODE": "symbol", "ITEM_NAME": "item_name", "AMOUNT": "amount"},
        universe_from="us_large_cap",
        universe_col="symbol",
        params={"symbol": "现金流量表", "indicator": "年报"},
        rotate_days=30,
        max_age_days=120,
        coerce_float_cols=["amount"],
        inject_const={"src": "datacenter", "as_of": "__TODAY__"},
        note="§166 R12-1：三表拆分之一（现金流量表）；"
        "symbol_param='stock' 防覆盖报表类型；值列 AMOUNT→amount; "
        "§204 R10-7：名单收敛为 us_large_cap（500 只），2026-10-29 生效（三表同改）",
    ),
]

# ============================================================
# v1.2 · 外盘接入新增表（2026-10-11；设计见 05 §20.2 待建清单 / ADR-13/14/15）
# ============================================================
# 关键决策（勿改，均有实测/审查背书）：
#   ① **港股双表**（ADR-13）：`hk_daily` 未复权价 + `hk_qfq_factor` **事件级**
#      乘数因子（源为日期**降序**、含 1900-01-01 哨兵行在尾）。拒绝"整表存
#      前复权价"——前复权基准随新除权改写全历史（us_daily_qfq 教训）。
#   ② **复权展开唯一入口** `alt.reader.expand_qfq_factor()`（P-A 定案）：
#      骨架 = 价格交易日 ∪ 因子事件日 + 升序 ffill（≡ merge_asof backward）。
#      ⚠ 禁止按交易日等值 join——左连接会**静默错价 80%**（00700 实证：事件日
#         2014-05-15 落在拆股停牌区间内、不在价格序列上，join 不上即整段沿用旧因子）。
#   ③ **轮转重建**（ADR-14）：`stock_hk_daily` 无日期增量参数 ⇒ 每只按
#      rotate_days 摊薄重拉（默认 7 天/轮 ≈40 分/天，06 §10.9 速率核算）。
#   ④ **单位口径**：volume=股 / amount=元（港元）——与主库 vol=手 / amount=千元
#      不同口径，跨库联查必须换算（R-21）。
#   ⑤ **判重键**（P-B 定案）：`["symbol","date"]` 保留；**实测义务**——编码期
#      拉 ≥20 只港股因子表，验证"单事件日单行"（18-审查记录 §4.2）。
P1_EX = [
    # —— 金十系央行利率（源端停更快照；与既有 _MACRO_A 同构）——
    # ⚠ 处置（老大 2026-10-12 19:1x 批复；mdf 18号 §15 登记变更）：
    #   **移出 mdf 程序线，归 Wind 来源范畴研究**——采集器
    #   `代码\_scratch\wind_macro_fetch.py` 已备，Wind 充值后一键续跑。
    #   此处**不删条目**（保结构），仅注记「Wind 线承接，暂缓建表」；
    #   既有 7 天复查轮询对该 2 表不再有意义（源端已停更 + 线路移交）。
    TableSpec(
        "macro_bank_brazil",
        "macro_bank_brazil_interest_rate",
        "P1",
        "single",
        "date",
        src_date_col="日期",
        subset="*",
        mode="once",
        max_age_days=45,
        update_every_days=7,
        note="巴西央行决议报告（金十源）【已陈旧】实测 156 行、止 2025-09-18；"
        "每 7 天复查一次源端是否恢复",
        known_stale="金十系源端已停更（实测止于 2025-09-18；接口可调、结构正常）；"
        "**Wind 线承接，暂缓建表**（18号 §15；采集器 wind_macro_fetch.py 已备）",
    ),
    TableSpec(
        "macro_bank_india",
        "macro_bank_india_interest_rate",
        "P1",
        "single",
        "date",
        src_date_col="日期",
        subset="*",
        mode="once",
        max_age_days=45,
        update_every_days=7,
        note="印度央行决议报告（金十源）【已陈旧】实测 232 行、止 2025-08-06",
        known_stale="金十系源端已停更（实测止于 2025-08-06；接口可调、结构正常）；"
        "**Wind 线承接，暂缓建表**（18号 §15；采集器 wind_macro_fetch.py 已备）",
    ),
    # —— 中行人民币牌价（枚举 17 币种 × **区间参数**，alt 库首个区间表）——
    # ⚠ 隐式分页（R-19）：接口内部按网页页码循环，一次调用可发多个 HTTP 请求，
    #   limiter 只记 1 次 ⇒ 区间分段 ≤1 年（实测 1 年 ≈2~3 页）。
    # ⚠ 批内同区间可摊薄 `_currency_boc_sina_map` 的 lru_cache 映射请求。
    TableSpec(
        "currency_boc_sina",
        "currency_boc_sina",
        "P1",
        "single",
        "date",
        src_date_col="日期",
        subset=["date", "symbol"],
        mode="enum",
        enum_param="symbol",
        enum_col="symbol",
        enum_values=[
            "美元",
            "英镑",
            "欧元",
            "澳门元",
            "泰国铢",
            "菲律宾比索",
            "港币",
            "瑞士法郎",
            "新加坡元",
            "瑞典克朗",
            "丹麦克朗",
            "挪威克朗",
            "日元",
            "加拿大元",
            "澳大利亚元",
            "新西兰元",
            "韩国元",
        ],
        range_params=("start_date", "end_date"),
        range_start="20120101",  # 实测可用的建库起点（YYYYMMDD）
        max_age_days=15,
        note="中行人民币牌价（新浪中行源）17 币种；区间分段 ≤1 年（隐式分页 R-19）；"
        "日更 = 最近 30 自然日 ≈18 请求/天",
    ),
    # —— HIBOR（DB-R8 接入；此前由引擎外独立脚本 refresh_hibor_alt.py 维护，已退休）——
    # ⚠ 该接口是**三参**（market / symbol / indicator）⇒ 依赖 R8-1 的 params 合并，
    #   否则只能绕过引擎（§198.2）。
    # ⚠ 期限枚举值：akshare 没有「12月」，12 个月期限的名叫「1年」（实测传 12月 抛 KeyError）。
    # ⚠ 源端每期限内部还有**隐式分页**（实测 隔夜 11 页 / 1年 15 页），limiter 只记 1 次请求。
    TableSpec(
        "hibor",
        "rate_interbank",
        "P1",
        "single",
        "date",
        src_date_col="报告日",
        subset=["date", "tenor"],
        mode="enum",
        enum_param="indicator",
        enum_col="tenor",
        max_age_days=15,
        enum_values=["隔夜", "1周", "2周", "1月", "2月", "3月", "6月", "1年"],
        params={"market": "香港银行同业拆借市场", "symbol": "Hibor港币"},
        rename={"利率": "rate", "涨跌": "change"},
        note="HIBOR 8 期限（东财源；tushare 侧限频1次/小时 ⇒ 主库该表已废弃）；"
        "长表口径（每期限一行，主键 [date,tenor]）；源端每期限有隐式分页",
    ),
]

P4_HK = [
    # —— 港股日线（未复权，1 请求/只；轮转重建）——
    TableSpec(
        "hk_daily",
        "stock_hk_daily",
        "P4_HK",
        "by_year",
        "date",
        src_date_col="date",
        subset=["symbol", "date"],
        mode="list",
        params={"adjust": ""},
        universe_from="master:hk_basic",
        universe_col="ts_code",
        universe_xform="strip_hk_suffix",
        rotate_days=7,
        max_age_days=15,
        core_metric_cols=["close"],
        note="港股日线【未复权】(1 请求/只)；轮转重建(7 天/轮) → alt/list_backfill.py；"
        "⚠ volume=股 / amount=元(港元)，与主库 vol=手 / amount=千元不同口径(R-21)；"
        "⚠ 拆股期间源侧可能缺行(00700 实测 2014-05-15~05-28 共 10 个交易日)；"
        "⚠ 复权展开唯一入口 alt.reader.expand_qfq_factor()",
    ),
    # —— 港股前复权因子（**事件级**，1 请求/只；轮转重建）——
    TableSpec(
        "hk_qfq_factor",
        "stock_hk_daily",
        "P4_HK",
        "single",
        "date",
        src_date_col="date",
        subset=["symbol", "date"],
        mode="list",
        params={"adjust": "qfq-factor"},
        universe_from="master:hk_basic",
        universe_col="ts_code",
        universe_xform="strip_hk_suffix",
        rotate_days=7,
        max_age_days=400,
        coerce_float_cols=["qfq_factor"],
        note="港股前复权因子【事件级】(1 请求/只)；⚠ 源为日期降序、含 1900-01-01 "
        "哨兵行(在尾) ⇒ 入库归一化: 转 float + 升序；⚠ 展开唯一入口 "
        "alt.reader.expand_qfq_factor()(骨架=价格日∪事件日)，禁自行 ffill；"
        "⚠ 哨兵行精度 ~3e-5(早期段残差)，见 09 §14.10 V6（P-C 条款）",
    ),
]

# ============================================================
# P0_EXT · 外盘基本面与估值（v1.4 外盘扩容，2026-10-23；OS-R1/R2 派单）
#   全部走 datacenter / other 档位，限 15 次/分；
#   每标的多请求（hk_fina_snap 1次 / hk_val_pct 3次），
#   由独立 fetcher（alt/oversize_fetch.py）处理，不走 list_backfill。
# ============================================================
P0_EXT = [
    # —— OS-R1 P0-1 港股基本面快照 ——
    # 源: stock_hk_financial_indicator_em → datacenter 档 15/分
    # 每标的 1 请求 × 2785 只 ≈ 2.95 h
    TableSpec(
        "hk_fina_snap",
        "stock_hk_financial_indicator_em",
        "P0_EXT",
        "single",
        "date",
        src_date_col=None,
        # §159 R10-D3（A 案）：主键由 [symbol, date] 改为 **[symbol]**
        # 原因：源端返回的是"当前快照"，无数据日期列；date 只能注入拉取日
        #       ⇒ 旧口径下每天重跑都算"新行"，表无限累积（实测 4,000 行 = 2,777 + 1,223 老批次）。
        # 现口径：按 symbol 覆盖，重跑恒为 2,777 行，date 仅表示"最近一次拉取日"。
        subset=["symbol"],
        mode="list",
        universe_from="master:hk_basic",
        universe_col="ts_code",
        universe_xform="strip_hk_suffix",
        symbol_param="symbol",
        symbol_col="symbol",
        rotate_days=30,
        max_age_days=45,
        inject_const={"date": "__TODAY__", "src": "datacenter-web", "as_of": "__TODAY__"},
        # ⚠ 源函数内部用 f'(SECUCODE="{symbol}.HK")' 过滤，
        #   故 symbol_param 实际无效（请求体用硬编码 .HK 后缀），
        #   但保留以符合 list 引擎契约；
        #   ⚠ akshare 内部 RENAME 映射会把中文列名转英文，
        #     实际落盘列见 alt/oversize_fetch.py 的 schema_fp 校验。
        note="港股基本面+估值快照（21列：总市值/港股市值/PE/PB/股息率/ROE/EPS/BPS等；"
        "东财 datacenter 档 15/分；每标的 1 请求，全量 2785 只 ≈ 2.95h；"
        "⚠ 源接口自动按 .HK 后缀过滤，symbols 需去后缀传入）",
    ),
    # —— OS-R1 P0-2 港股十年估值分位 ——
    # 源: stock_hk_valuation_baidu × 3 个 indicator → other 档 15/分
    # 每标的 3 请求 × 2785 只 ≈ 8.85 h（但与 R1 的 datacenter 可并行）
    TableSpec(
        "hk_val_pct",
        "stock_hk_valuation_baidu",
        "P0_EXT",
        "by_year",
        "date",
        src_date_col="date",
        subset=["symbol", "indicator", "date"],
        mode="list",
        universe_from="master:hk_basic",
        universe_col="ts_code",
        universe_xform="strip_hk_suffix",
        symbol_param="symbol",
        symbol_col="symbol",
        # rotate_days=0：本表由 alt.oversize_fetch 专用（3 indicator），
        # 走 list_backfill 会因 indicator 缺省='总市值' 而写错数据（§163）
        rotate_days=0,
        max_age_days=45,
        params={"period": "近十年"},
        inject_const={"src": "baidu", "as_of": "__TODAY__"},
        coerce_float_cols=["value"],
        note="港股估值时序（市盈率TTM/市盈率静/市净率，各 period=近十年 ≈ 731 行/2016-10-25起）；"
        "百度 other 档 15/分；每标的 3 请求，全量 ≈ 8.85h；"
        "⚠ 需 OS-R1 独立 fetcher（alt.oversize_fetch.py，3 indicator + 分位算法），不走 list_backfill；"
        "⚠ period=近十年（审查方 §86 P0-2 实测：近十年 731 点 vs 全部 629 点，分位偏移最大 31.4pp）；"
        "⚠ 分位算法 CK-13 必须剔非正值，CK-14 三道门禁 cur>0 & n_pos>=100 & n_total>=520",
    ),
]

# ============================================================
# P2 · DB-R11 新增 14 张（2026-10-30；§220 派单）
#   QDII 外盘 2 · CFTC 4 · 债券 4(+1 区间) · 外盘商品 1 · 上金所? 无
#   ⚠ 全部为**实测字段**（2026-10-30 逐函数探针），不是猜测。
#   ⚠ 快照表（qdii_spot_* / cb_redeem / commodity_foreign）不可回补，
#      max_backfill_days=0，只能从接入日起向后累积。
# ============================================================
P2 = [
    # —— A 块：QDII 场内快照（两张列不同，禁止合并）——
    TableSpec(
        "qdii_spot_asia",
        "qdii_a_index_jsl",
        "P2",
        "by_year",
        "trade_date",
        src_date_col=None,
        subset=["trade_date", "代码"],
        mode="once",
        max_age_days=15,
        max_backfill_days=0,
        force_str_cols=["涨幅", "指数涨幅", "溢价率"],
        note="QDII 亚太快照（20 行 × 17 列，实测 2026-10-30）；"
        "⚠ 源端无日期列 ⇒ 注入 trade_date；快照不可回补；"
        "⚠ qdii_e_comm_jsl 与 qdii_e_index_jsl 返回完全相同（§215），不接",
    ),
    TableSpec(
        "qdii_spot_euro",
        "qdii_e_index_jsl",
        "P2",
        "by_year",
        "trade_date",
        src_date_col=None,
        subset=["trade_date", "代码"],
        mode="once",
        max_age_days=15,
        max_backfill_days=0,
        force_str_cols=["涨幅", "T-1指数涨幅", "T-1溢价率"],
        note="QDII 欧洲快照（20 行 × 18 列，含 T-2净值/T-1估值/T-1溢价率）；"
        "⚠ 与 asia 表**列不同**，故两张物理表；源端无日期列 ⇒ 注入 trade_date",
    ),
    # —— A2：交易所口径 ETF 份额（仅上交所；深交所源端坏）——
    TableSpec(
        "etf_scale_sse",
        "fund_etf_scale_sse",
        "P2",
        "by_year",
        "trade_date",
        src_date_col="统计日期",
        date_param="date",
        date_param_lag_days=1,
        subset=["trade_date", "基金代码"],
        mode="once",
        max_age_days=15,
        max_backfill_days=0,
        note="上交所官方 ETF 份额（593~923 行 × 6 列）；"
        "⚠ 源端**当日份额次日才发布**（20261030 KeyError / 20261029=923 行）"
        "⇒ date_param_lag_days=1 取 T-1；"
        "⚠ 深市对应表为 etf_scale_szse（R12 已接入）——"
        "akshare 原函数在 pandas>=2.0 下 read_excel(bytes) 报 TypeError，"
        "已由 alt/compat.patch_akshare() 修复；注意两所口径不同："
        "本表为 T-1，SZSE 为 T 日实时快照，跨所汇总须先对齐日期",
    ),
    TableSpec(
        "etf_scale_szse",
        "fund_etf_scale_szse",
        "P2",
        "by_year",
        "trade_date",
        src_date_col=None,
        subset=["trade_date", "基金代码"],
        mode="once",
        max_age_days=15,
        max_backfill_days=0,
        note="深交所官方 ETF 份额（实测 1,083 行 × 10 列）；"
        "⚠ 源端无日期列 ⇒ 注入 trade_date；纯快照表须日更累积；"
        "⚠ akshare 原函数在 pandas>=2.0 下 read_excel(bytes) 报 TypeError，"
        "已由 alt/compat.patch_akshare() 修（同一端点重实现，仅加 BytesIO）",
    ),
    # —— B 块：CFTC 四张（商品两张列名相同值不同、外汇两张同理 ⇒ 必须 4 张物理表）——
    TableSpec(
        "cftc_goods_nc",
        "macro_usa_cftc_c_holding",
        "P2",
        "single",
        "trade_date",
        src_date_col="日期",
        subset=["trade_date"],
        mode="once",
        update_every_days=7,
        max_age_days=15,
        max_backfill_days=0,
        note="CFTC 商品**非商业**持仓（投机盘）1986 起 1,941 行 × 37 列；"
        "非商业 = 投机盘；商业 = 套保盘 —— 这是它们全部价值所在；"
        "⚠ 与 cftc_goods_merchant 列名完全相同但值不同，禁合并",
    ),
    TableSpec(
        "cftc_goods_merchant",
        "macro_usa_cftc_merchant_goods_holding",
        "P2",
        "single",
        "trade_date",
        src_date_col="日期",
        subset=["trade_date"],
        mode="once",
        update_every_days=7,
        max_age_days=15,
        max_backfill_days=0,
        note="CFTC 商品**商业**持仓（套保盘）1,941 行 × 37 列；"
        "⚠ 与 cftc_goods_nc 列名相同、值不同（a.equals(b)=False），禁合并",
    ),
    TableSpec(
        "cftc_fx_nc",
        "macro_usa_cftc_nc_holding",
        "P2",
        "single",
        "trade_date",
        src_date_col="日期",
        subset=["trade_date"],
        mode="once",
        update_every_days=7,
        max_age_days=15,
        max_backfill_days=0,
        note="CFTC 外汇**非商业**持仓（投机盘）1,941 行 × 28 列；"
        "⚠ 与 cftc_fx_merchant 列名相同但值不同，禁合并",
    ),
    TableSpec(
        "cftc_fx_merchant",
        "macro_usa_cftc_merchant_currency_holding",
        "P2",
        "single",
        "trade_date",
        src_date_col="日期",
        subset=["trade_date"],
        mode="once",
        update_every_days=7,
        max_age_days=15,
        max_backfill_days=0,
        note="CFTC 外汇**商业**持仓（套保盘）1,941 行 × 28 列；"
        "⚠ 与 cftc_fx_nc 列名相同、值不同，禁合并",
    ),
    # —— C 块：债券 ——
    # bond_china_yield：跨度 >约 1 年 **静默返空**（实测 13 个月=0 行 / 10 个月=609 行）
    #   ⇒ 引擎走 range_params（按年切段）；本表无枚举维度（enum_values 为空）
    #     ⇒ run_range_spec 的内层循环会迭代一次 val=None（DB-R11b §225）。
    TableSpec(
        "bond_yield_cn",
        "bond_china_yield",
        "P2",
        "by_year",
        "trade_date",
        src_date_col="日期",
        subset=["trade_date", "曲线名称"],
        mode="once",
        range_params=("start_date", "end_date"),
        range_start="20160101",  # DB-R11c：20200101 → 20160101
        max_age_days=15,
        max_backfill_days=240,
        note="中债收益率曲线（曲线名称 × 10 期限，实测 20260101~20261029=609 行）；"
        "⚠ 源端**仅返回 3 种曲线**：中债国债 / 中债中短期票据(AAA) / 中债商业银行普通债(AAA)"
        "（**不是**国债/地方债/金融债/信用债全套，§226 P3-3 更正 §219 的设计假设）；"
        "⚠ 单次跨度**不得超过约 1 年**，超了静默返回空表 ⇒ 引擎按年切段；"
        "max_backfill_days=240（交易日口径）；回补脚本按季度切片；"
        "起点 20160101（opt_daily 与中债曲线的最早可得年份）；"
        "2016–2019 实测逐年 750~756 行",
    ),
    TableSpec(
        "bond_yield_us",
        "bond_zh_us_rate",
        "P2",
        "by_year",
        "trade_date",
        src_date_col="日期",
        subset=["trade_date"],
        mode="once",
        params={"start_date": "20100101"},
        max_age_days=15,
        max_backfill_days=0,
        note="中美国债收益率 + 10Y-2Y 利差 + GDP（9,377 行 × 13 列）；"
        "⚠ 函数内部**分页 19 次、约 8s**；"
        "⚠ 与派单差异：**不设 date_param**——引擎会把 target_date（当日）传给 "
        "start_date，实测当日单点常返 0 行；改为固定 params.start_date=20100101 "
        "全量重拉（落盘按 trade_date 去重，幂等）",
    ),
    # —— DB-R14（§257）：股东户数 / 基金公司规模 / 上交所期权官方统计 ——
    TableSpec(
        "stock_gdhs",
        "stock_zh_a_gdhs",
        "P2",
        "single",
        "trade_date",
        src_date_col="公告日期",
        subset=["trade_date", "代码", "报告期"],
        mode="enum",
        enum_param="symbol",
        enum_col="报告期",
        enum_values=(
            [f"2014{md}" for md in ("0630", "0930", "1231")]
            + [f"{y}{md}" for y in range(2015, 2026) for md in ("0331", "0630", "0930", "1231")]
            + [f"2026{md}" for md in ("0331", "0630", "0930")]
        ),
        update_every_days=90,
        max_age_days=95,
        note="股东户数（筹码集中度，20140630 起每季全市场，20250930 期实测 5,272 行）；"
        "enum=报告期（季末），**共 50 期已确认有数据**——未来期会 TypeError"
        "且单值失败会毒整表，故**绝不追加未来期**；"
        "⚠ 维护动作：每年 4 月底（年报/一季报披露完）在 enum_values 追加当年 0331 与上年 1231；"
        "subset 的 trade_date=公告日期；报告期本身存于「报告期」列；"
        "每期内部 5~11 个分页请求（随上市公司数增长）",
    ),
    TableSpec(
        "fund_aum_em",
        "fund_aum_hist_em",
        "P2",
        "single",
        "trade_date",
        has_date=False,
        subset=["基金公司", "年份"],
        mode="enum",
        enum_param="year",
        enum_col="年份",
        enum_values=[str(y) for y in range(2019, 2027)],
        update_every_days=30,
        inject_const={"fetch_date": "__TODAY__"},
        note="基金公司管理规模（东财，2019~2026 每年一份快照，实测 147~205 行 × 9 列："
        "总规模/股票型/混合型/债券型/指数型/QDII）；"
        "⚠ 源端无日期列 ⇒ **has_date=False**（无日期表，io 强制 single 布局合并写回），"
        "年份存「年份」列（enum_col），拉取时间存 fetch_date（inject_const=__TODAY__）；"
        "⚠ enum 只列 2019~2026（已实测年份），未来年会失败毒整表；"
        "⚠ 维护动作：**每年 1 月在 enum_values 追加新年份**；"
        "「汇金 ETF 化」的公司维度，与 etf_scale_sse/szse（标的维度）互补",
    ),
    TableSpec(
        "fund_stock_position_lg",
        "fund_stock_position_lg",
        "P2",
        "single",
        "trade_date",
        src_date_col="date",
        subset=["trade_date"],
        mode="once",
        update_every_days=7,
        max_age_days=10,
        note="股票型基金仓位（乐咕乐股，实测 459 行 2017-12-04~2026-10-30，"
        "周频每周五更新，非零率 100%，最新 96.70→96.95→97.29）；"
        "⚠ 同族 fund_balance_position_lg（平衡混合型）已停更 2025-12-12 后恒 0，"
        "故改用本表 + fund_linghuo_position_lg 两个活品类；"
        "股票型含指数基金 ⇒ 常年 95%+ 属正常口径",
    ),
    TableSpec(
        "fund_linghuo_position_lg",
        "fund_linghuo_position_lg",
        "P2",
        "single",
        "trade_date",
        src_date_col="date",
        subset=["trade_date"],
        mode="once",
        update_every_days=7,
        max_age_days=10,
        note="灵活配置型基金仓位（乐咕乐股，实测 459 行 2017-12-04~2026-10-30，"
        "周频每周五更新，非零率 100%，最新 87.33→86.86→87.79）；"
        "⚠ 与 fund_stock_position_lg 的仓位差本身有信息量（主动权益实际仓位）",
    ),
    TableSpec(
        "option_sse_stats",
        "option_daily_stats_sse",
        "P2",
        "by_year",
        "trade_date",
        src_date_col=None,
        subset=["trade_date", "合约标的代码"],
        mode="once",
        date_param="date",
        date_param_lag_days=0,
        max_age_days=15,
        max_backfill_days=0,
        note="上交所期权每日统计（每日 5 行 × 12 列：5 个标的的 总成交量/认购成交量/"
        "认沽成交量/官方认沽认购比/总持仓 等）；2018-01-10 起有（1→2→5 行随标的扩容）；"
        "⚠ 源端无日期列 ⇒ 注入 trade_date；dates 策略 1 请求/天；"
        "⚠ 仅上交所 5 标的——深交所/中金所期权不在内；"
        "官方认沽认购比可与派生 opt_pcr **交叉验证**（独立源互核）",
    ),
    TableSpec(
        "cb_redeem",
        "bond_cb_redeem_jsl",
        "P2",
        "by_year",
        "trade_date",
        src_date_col=None,
        subset=["trade_date", "代码"],
        mode="once",
        max_age_days=15,
        max_backfill_days=0,
        force_str_cols=["强赎天计数", "强赎条款", "强赎状态"],
        note="可转债强赎（318 行 × 18 列，代码唯一 318/318）；"
        "⚠ 源端无日期列 ⇒ 注入 trade_date；快照表须日更累积；"
        "强赎天计数含 HTML，故强制转字符串",
    ),
    TableSpec(
        "bond_index_composite",
        "bond_composite_index_cbond",
        "P2",
        "single",
        "trade_date",
        src_date_col="date",
        subset=["trade_date"],
        mode="once",
        params={"indicator": "财富", "period": "总值"},
        update_every_days=7,
        max_age_days=45,
        note="中债综合指数（6,207 行 × 2 列 date/value；源列小写 ⇒ src_date_col=date）",
    ),
    TableSpec(
        "bond_index_new_composite",
        "bond_new_composite_index_cbond",
        "P2",
        "single",
        "trade_date",
        src_date_col="date",
        subset=["trade_date"],
        mode="once",
        params={"indicator": "财富", "period": "总值"},
        update_every_days=7,
        max_age_days=45,
        note="中债新综合指数（6,207 行；与综合指数同日不同值）",
    ),
    TableSpec(
        "bond_index_treasury",
        "bond_treasury_index_cbond",
        "P2",
        "by_year",
        "trade_date",
        src_date_col="date",
        subset=["trade_date", "period"],
        mode="enum",
        enum_param="period",
        enum_col="period",
        enum_values=["5Y", "10Y"],  # 实测 '1Y'/'3Y' 直接 KeyError
        params={"indicator": "财富"},
        update_every_days=7,
        max_age_days=45,
        note="中债国债指数（5Y/10Y 各 4,704 行；⚠ '1Y'/'3Y' 实测 KeyError ⇒ 只登记 2 档）",
    ),
    # —— 外盘商品：**list 型参数**（首批 6 品种，符号取自 subscribe 清单实测：GC/CL/HG/S/SI/C）——
    TableSpec(
        "commodity_foreign",
        "futures_foreign_commodity_realtime",
        "P2",
        "by_year",
        "trade_date",
        src_date_col="日期",
        subset=["trade_date", "symbol"],
        mode="list",
        symbol_param="symbol",
        symbol_col="symbol",
        symbol_as_list=True,
        universe_from="commodity_foreign_universe",
        universe_col="symbol",
        rotate_days=1,
        max_age_days=1,
        max_backfill_days=0,
        note="外盘商品实时（symbol 须传 **list**，引擎 symbol_as_list=True）；"
        "清单源 commodity_foreign_universe（6 品种 GC/CL/HG/S/SI/C），"
        "rotate_days=1 ⇒ 每日全量 6 只一次批拉；"
        "实测可订阅代码取自 subscribe_exchange_symbol（返回**代码**不是中文名）；"
        "⚠ 仅实时快照无历史 ⇒ 只能从接入日起累积",
    ),
]

ALL_SPECS = P0 + P1 + P1_EX + P3 + P4 + P4_HK + P0_EXT + P2
BY_NAME = {s.name: s for s in ALL_SPECS}

# §182 R15-4b（核实后选项①）：金十系 **14 张已登记停更**表，实测滞后 363~442 天
#   （2026-10-28 盘上核对）——max_age_days=45 会让每轮体检都报「高度可疑」，
#   淹没真问题（告警疲劳）。放宽到 **720 天（2 年）**；spec 定义与历史数据**均保留**。
#   ⚠ 只改这一字段，不动 known_stale/note/取数参数。
_RETIRED_AGE_720 = frozenset(
    {
        "macro_usa_cpi",
        "macro_usa_core_cpi",
        "macro_usa_gdp",
        "macro_usa_unemp",
        "macro_usa_non_farm",
        "macro_usa_ppi",
        "macro_usa_adp",
        "macro_bank_usa",
        "macro_bank_euro",
        "macro_bank_uk",
        "macro_bank_japan",
        "macro_bank_australia",
        "macro_bank_swiss",
        "macro_euro_cpi",
    }
)
for _sp in ALL_SPECS:
    if _sp.name in _RETIRED_AGE_720:
        _sp.max_age_days = 720

BY_TIER: dict = {}
for _s in ALL_SPECS:
    BY_TIER.setdefault(_s.tier, []).append(_s)

# ⚠ tier 清单的**单一真源**（2026-09-21 新增）:
#   原先 update.py / backfill.py / verify_spec.py 的 CLI 各自硬编码
#   `choices=["P0","P1","P3"]`，本文件的 summary() 也硬编码 `("P0","P1","P3")`
#   → 新增 P4 组后**四处全部漏改**，表现为 `--tier P4` 直接报错
#     （但默认无参运行不受影响，故不易察觉）。
#   这与本项目高频缺陷族"两个结构各管一摊"同源：
#     凡需要与 ALL_SPECS 联动的清单，都应**动态派生**而非手写，
#     否则新增 tier 时只改一处、且全程不报错。
#   现统一从 BY_TIER 派生（保序：按 ALL_SPECS 的登记顺序）。
TIERS = list(BY_TIER)


def get(name):
    """按表名取规格"""
    if name not in BY_NAME:
        raise KeyError(f"未登记的表: {name}（可选: {sorted(BY_NAME)}）")
    return BY_NAME[name]


def tier_specs(tier):
    """取某优先级的全部规格"""
    return list(BY_TIER.get(tier, []))


def summary():
    """规格概览（供 dry-run 打印）"""
    out = []
    for t in TIERS:  # ⚠ 用 TIERS 而非硬编码（见上方说明）
        specs = BY_TIER.get(t, [])
        out.append(
            {
                "tier": t,
                "tables": len(specs),
                "requests": sum(s.n_requests() for s in specs),
                "names": [s.name for s in specs],
            }
        )
    return out


# ============================================================
# akshare 兼容补丁（DB-R12，2026-11-01）
#   ⚠ 仅修 ak.fund_etf_scale_szse 在 pandas>=2.0 下的 read_excel(bytes) TypeError。
#     其余 akshare 函数一律不动。补丁幂等，重复 import 无副作用。
# ============================================================
from alt.compat import patch_akshare as _patch_akshare  # noqa: E402

_patch_akshare()
