# -*- coding: utf-8 -*-
"""
common/parquet_store.py — 按代码分文件的 Parquet 增量存储
==========================================================
统一此前散落在 intraday_update / redtide_supply / fund_nav_update 三处的
"读 existing → concat → drop_duplicates → 排序 → 写回" 重复实现（12 处）。

核心语义：
  - 每个 ts_code 一个 parquet 文件，行主键为 subset（如 trade_date / nav_date）
  - 合并时按 subset 去重，keep="last" 保证新数据覆盖旧数据
  - 列顺序与既有文件对齐，避免 Parquet schema 漂移
"""

import os
import sys
import threading
from contextlib import contextmanager

import pandas as pd

from common.concurrency import (
    cleanup_pid_tmp,
    file_lock,
    pid_tmp_path,
    replace_with_retry,
)
from common.paths import ensure_dir

# 目录级写锁：一次 parquet 读改写可能持续数秒（年末大文件），给足等待时间。
_WRITE_LOCK_TIMEOUT = 300.0
_WRITE_LOCK_RETRY_MS = 15
_WRITE_LOCK_NAME = ".write.lock"
_TLS = threading.local()


@contextmanager
def _dir_write_lock(dir_path):
    """目标目录级跨进程写锁（`<dir>/.write.lock`），同线程可重入。

    为什么按目录而不是按文件：`upsert_by_year` / `upsert_grouped` 会连续
    读改写同一目录下的多个 parquet；按文件加锁无法阻止两个实例交错
    「读旧 → 写回」，目录级锁把整批写入串行化。

    重入：`upsert_by_year` 持锁后调用 `merge_append`，后者不应再次
    抢同一把锁（`O_EXCL` 会自己把自己锁死），故同线程深度计数跳过。
    """
    key = os.path.abspath(dir_path)
    depth = getattr(_TLS, "depth", None)
    if depth is None:
        depth = _TLS.depth = {}
    if depth.get(key, 0) > 0:
        depth[key] += 1
        try:
            yield
        finally:
            depth[key] -= 1
            if depth[key] <= 0:
                depth.pop(key, None)
        return

    ensure_dir(dir_path)
    with file_lock(
        os.path.join(dir_path, _WRITE_LOCK_NAME),
        timeout=_WRITE_LOCK_TIMEOUT,
        retry_ms=_WRITE_LOCK_RETRY_MS,
    ):
        depth[key] = 1
        try:
            yield
        finally:
            depth.pop(key, None)


def _invalidate_reader_cache(path_or_dir, table=None):
    """写入后失效 reader 的布局/代码清单缓存。

    为什么必须做（2026-09-19）:
      reader 的 list_codes / codes_from_store / detect_layout 都带了缓存，
      但**写入数据会改变结果**（新代码入库、空目录首次出现年度文件会改变布局判定）。
      若不清缓存，同进程内后续读取会拿到陈旧值 —— 这类"写后读旧"不会报错。

    ⚠ 延迟导入 reader：reader 依赖本模块的 list_parquet_files，
      顶层互相 import 会循环导入。

    参数:
        path_or_dir: 写入目标（文件或目录）
        table:       显式指定表名（优先）；None 则从路径推断
    """
    try:
        from common import reader
    except Exception as exc:
        print(
            f"[common.parquet_store] 延迟导入 reader 失败（不清缓存）: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return
    try:
        if not table:
            p = str(path_or_dir).rstrip("\\/")
            if p.endswith(".parquet"):
                table = os.path.basename(os.path.dirname(p))  # 文件 → 父目录名
            else:
                table = os.path.basename(p)  # 目录 → 目录名
        if table:
            reader.clear_cache(table)
    except Exception:
        pass


# ============================================================
# 目录扫描工具
# ============================================================
def list_parquet_files(dir_path, sort=False, with_dir=False):
    """列出目录下的 parquet 文件（仅文件名）。

    此前该逻辑在 14 个模块里各写一遍(listdir + endswith 过滤),
    统一到此以便统一行为(目录不存在时返回空列表而非抛异常)。

    参数:
        dir_path: 目录路径（不存在则返回 []）
        sort:     True 则按文件名排序（年份分区场景需要）
        with_dir: True 则返回完整路径
    返回:
        文件名列表（或完整路径列表）
    """
    if not dir_path or not os.path.isdir(dir_path):
        return []
    files = [f for f in os.listdir(dir_path) if f.endswith(".parquet")]
    if sort:
        files.sort()
    if with_dir:
        return [os.path.join(dir_path, f) for f in files]
    return files


def count_parquet_files(dir_path):
    """统计目录下 parquet 文件数（目录不存在返回 0）"""
    return len(list_parquet_files(dir_path))


def dir_size_bytes(dir_path, pattern=".parquet"):
    """统计目录（含子目录）内匹配文件的总字节数。"""
    total = 0
    if not os.path.isdir(dir_path):
        return 0
    for dp, _dn, fn in os.walk(dir_path):
        for f in fn:
            if f.endswith(pattern):
                try:
                    total += os.path.getsize(os.path.join(dp, f))
                except OSError:
                    pass
    return total


_FSYNC_WRITE_FLAGS = os.O_RDWR | getattr(os, "O_BINARY", 0)
_FSYNC_WARNED = False


def _fsync_warn_once(path, err):
    """降级告警每进程只打印一次（避免逐文件刷屏）。"""
    global _FSYNC_WARNED
    if _FSYNC_WARNED:
        return
    _FSYNC_WARNED = True
    print(
        f"[WARN] fsync 降级: {os.path.basename(str(path))} "
        f"errno={getattr(err, 'errno', '?')}（本进程仅提示一次）"
    )


def _fsync_file(path):
    """把文件内容刷到物理介质。返回 True=已执行且成功；False=降级（未生效）。

    E-05（2026-10-11 三轮架构审查）: 原子写的 `os.replace` 只保证**目录项**
    换名原子，不保证**数据**已落盘 —— 断电时可能出现"新文件名 + 空/半内容"。
    与 btf `events.jsonl` 的 fsync 纪律相比，主库侧此前投入不对等（同为
    数据可靠性关键路径）。此处补齐：写后 fsync 再 replace。

    2026-11-03 修复（CC-FSYNC-1）: 原实现用 os.O_RDONLY 打开后 fsync ——
    Windows 的 FlushFileBuffers 要求句柄带 GENERIC_WRITE，O_RDONLY 必然
    errno 9(EBADF)，且被 except 静默吞掉 ⇒ 自 2026-10-11 起从未生效。
    改用写句柄；打不开时回落 O_RDONLY（POSIX 只读挂载下仍有效）。

    ⚠ 目录级 fsync（POSIX 才需要，用于持久化 rename 本身）在 Windows 不可用
      —— 故整个函数 best-effort：失败只降级（不阻断写入）。
    """
    try:
        fd = os.open(path, _FSYNC_WRITE_FLAGS)
    except OSError:
        try:
            fd = os.open(path, os.O_RDONLY)  # POSIX 只读挂载兜底
        except OSError:
            return False
    try:
        os.fsync(fd)
    except OSError as e:
        _fsync_warn_once(path, e)
        return False
    finally:
        os.close(fd)
    return True


def _fsync_dir(path):
    """目录项持久化（POSIX only；Windows 打开目录句柄会失败 ⇒ 跳过）。"""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _existing_schema(path):
    """既有 parquet 的 arrow schema（读不到 ⇒ None）。"""
    try:
        import pyarrow.parquet as pq

        return pq.read_schema(path)
    except Exception as exc:
        print(
            f"[common.parquet_store] 读既有 schema 失败 {path}: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return None


def _write_aligned(df, path, schema):
    """按既有 schema 落盘（列序 + 类型对齐）→ True；不可对齐 → False。

    为什么必须做（2026-10-11 实证，E-01 写盘副作用）:
      pandas 往返会**丢 arrow 类型** —— 全空列 `null` ⇄ `double`、
      `string` ⇄ `large_string`（实证 dividend.stk_bo_rate、
      namechange.end_date）。同一表不同年份分区的 schema 若漂移，
      跨分区读会在 `pa.concat_tables` 直接 ArrowInvalid
      （btf `data/quality.py::_check_cc4_events` 即在此崩）。
      以**既有文件的 schema 为权威**（本函数）＝写入永不引入漂移。
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    cols = list(schema.names)
    if set(cols) != set(df.columns):
        return False  # 列集合变化 ⇒ 交回默认写（由上层判结构）
    try:
        table = pa.Table.from_pandas(df[cols], preserve_index=False)
        table = table.cast(schema)
    except Exception as e:
        print(f"  [WARN] schema 对齐失败（回退默认写，可能引入漂移）: {str(e)[:90]}")
        return False
    pq.write_table(table, path)
    return True


def _atomic_write_parquet(df, path, schema=None):
    """原子写 parquet：先写 `{path}.{pid}.{uuid}.tmp`，fsync，再 os.replace。

    为什么（2026-09-30 DB2）:
      to_parquet 直接覆盖原文件，写中途崩溃/断电会同时失去新旧数据 ——
      原文件已被截断且无法回退。原子写保证任一时刻磁盘上要么是旧文件、
      要么是完整新文件。

    E-05（2026-10-11）: 在 replace **之前**对 .tmp 做 fsync —— 否则
    "崩溃安全"只覆盖进程崩溃，不覆盖断电（数据仍在页缓存里）。

    D3（2026-11-21）:
      - tmp 名带 PID + uuid：原固定 `{path}.tmp` 会让两个进程互相覆盖
        对方的半成品；
      - `os.replace` 走 `replace_with_retry`（WinError 32/5，40×15ms）；
      - 启动/失败时只清理**本进程**的 tmp（不删他人正在写的文件）。

    schema 参数（2026-10-11）: 传入既有文件的 arrow schema 时按其对
    列序/类型落盘（防跨分区漂移，见 `_write_aligned`）。
    """
    cleanup_pid_tmp(path)  # 上次本进程崩溃遗留的 tmp
    tmp = pid_tmp_path(path)
    try:
        if schema is None or not _write_aligned(df, tmp, schema):
            df.to_parquet(tmp, index=False)
        _fsync_file(tmp)  # E-05: 数据先落盘，再换名
        replace_with_retry(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(os.path.dirname(os.path.abspath(path)))  # E-05: 目录项（POSIX）
    # REQ-20261218-01 D1b-G1：stock_basic 元数据快照写盘成功后记 snapshot 事件（仅生产路径；
    # 失败仅 WARN 不阻断写盘）
    try:
        from tools.db.ingest_ts import maybe_record_stock_basic_write

        maybe_record_stock_basic_write(str(path), int(len(df)))
    except Exception as _ing_exc:  # noqa: BLE001
        print(
            f"[WARN] ingest_registry stock_basic 记录失败（不阻断）：{type(_ing_exc).__name__}: {_ing_exc}",
            file=sys.stderr,
        )


def _arrow_table_equal(a, b):
    """Arrow 层逐缓冲比较。更严格（含 schema/dtype/行序）⇒ 为真必无变化，为假交回精判。"""
    try:
        import pyarrow as pa

        return bool(
            pa.Table.from_pandas(a, preserve_index=False).equals(
                pa.Table.from_pandas(b, preserve_index=False)
            )
        )
    except Exception as exc:
        print(
            f"[common.parquet_store] Arrow 层比较失败（交回精判）: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return False


def _values_changed(existing, combined, keys):
    """同键行是否存在**值级差异**（行数不变时判断"是否真的无变化"）。

    用途（E-02，2026-10-11 三轮架构审查）：
      `merge_append` 原实现用 `added = len(combined) - len(existing) <= 0` 作为
      "无变化、不写盘"的判据 —— 但该判据**只数行数**，于是「同键值修正」
      （源端更正数据 / 复权因子刷新 / 口径变更重写）永远算不出 added，
      **该表此后永远冻结在旧值上**（不报错、日志显示 ok）。
      实证代价：single 布局表（一表一文件）没有第二条写入路径可绕开。

    判定口径（保守：拿不准时判"有变化"→ 写盘）：
      - 列集合不同（新增/删除列）⇒ 有变化
      - 行数不等或键集合不一致 ⇒ 有变化（交调用方按原语义处理）
      - 逐键对齐后**逐列比较**：dtype 差异（int64 vs float64）不算变化；
        NaN 与 NaN 视为相同（`assert_frame_equal` 默认语义）。
    """
    if set(existing.columns) != set(combined.columns):
        return True
    if len(existing) != len(combined):
        return True
    cols = list(existing.columns)
    # CC-PERF-1 C2（2026-11-03）：Arrow 层逐缓冲快判。Table.equals 比
    # `assert_frame_equal(check_dtype=False)` **更严格**（含 schema/dtype/行序）
    # ⇒ 为真必无变化 ⇒ 单向安全；为假（含 dtype 差异）回落原精判，结论不变。
    # 实测 942,579 行 × 20 列：原实现 5.62 s → 快判 0.049 s（115×）。
    if _arrow_table_equal(existing[cols], combined[cols]):
        return False
    old = existing.set_index(keys).sort_index()
    new = combined[cols].set_index(keys).sort_index()
    if not old.index.equals(new.index):
        return True
    try:
        from pandas.testing import assert_frame_equal

        assert_frame_equal(old, new, check_dtype=False, check_names=False)
        return False
    except AssertionError:
        return True


def merge_append(path, new_df, subset, sort_by=None, keep="last"):
    """把 new_df 合并进 path，按 subset 去重后写回。

    参数:
        path: parquet 文件路径（不存在则新建）
        new_df: 待追加的 DataFrame
        subset: 去重主键。
                - 字符串/列表: 按指定列判重
                - None 或 "*": **全列判重**(安全兜底, 适用于单日多行
                  且主键不易穷举的接口, 如 top_inst / index_weight)
                注意: 若单日有多行而 subset 只给了日期列, 同一天的多行
                会被判为重复而丢失 —— 这类接口必须用复合主键或 "*"。
        sort_by: 排序列（None 则保持插入顺序）
        keep: 去重保留策略，默认 last（新数据优先）
    返回:
        (changed: bool, added_rows: int)
        ⚠ 语义（E-02 起）：`changed=True, added_rows=0` ＝ **同键值修正已落盘**
          （行数未增）。调用方的"已更新"计数应看 changed，行数增长看 added_rows。
    """
    if new_df is None or len(new_df) == 0:
        return False, 0

    if subset in (None, "*"):
        keys = None  # pandas: subset=None → 全列判重
    else:
        keys = [subset] if isinstance(subset, str) else list(subset)

    # D3：同一目录的 parquet 读改写必须跨进程串行（否则两个实例各自
    # 「读旧 → 写回」，后写者覆盖前者整批新增）；同线程由锁深度重入。
    with _dir_write_lock(os.path.dirname(os.path.abspath(path))):
        return _merge_append_locked(path, new_df, keys, sort_by, keep)


def _merge_append_locked(path, new_df, keys, sort_by, keep):
    if os.path.exists(path):
        existing = pd.read_parquet(path)
        # R2303：既有分区缺少去重键 ⇒ 显式 SCHEMA_DRIFT。
        # 该分支原本必然由 pandas 抛裸 KeyError（"None of [...] are in the
        # columns"），堆栈不可诊断；改为带两侧列集的消息，成功路径零变化。
        if keys:
            missing = [c for c in keys if c not in existing.columns]
            if missing:
                raise KeyError(
                    f"[SCHEMA_DRIFT] 既有分区缺少去重键 {missing} | file={path} | "
                    f"既有列={list(existing.columns)} | 传入列={list(new_df.columns)}"
                )
        # schema 对齐基准（2026-10-11）：以**既有文件**的 arrow schema 为权威，
        # 写盘时按其列序/类型落盘 —— 否则 pandas 往返会引入跨分区漂移
        # （实证 dividend.stk_bo_rate `double`→`null`、namechange.end_date
        #  `string`→`large_string`，跨分区读在 `pa.concat_tables` 直接崩）。
        schema = _existing_schema(path)
        # DB-R10b：既有文件的重复行**不应**稀释"新增"的判定基准。
        # 原实现用 len(existing) 作基准 ⇒ 只要旧文件自带重复，
        # added 就会被算成负数 ⇒ 命中最下方"行数减少→不写盘"守卫
        # ⇒ 该分区永久无法插入新行（且 fail=0，上层无感）。
        # 实证 fx_daily/2026.parquet：13,657 行含 1,543 重复，补 313 行时
        # added 算成 −1,272，301 个日期一行未落（2026-10-29 §208 §4.2）。
        # CC-PERF-1 C1（2026-11-03）：分离去重。判据 `sort_by ∈ keys` 且两侧
        # 该列值域**不相交** ⇒ 键空间真不相交 ⇒ dedup(E∪N)=dedup(E)∪dedup(N)，
        # 省掉第二次全列去重为**恒等变形**（实测 moneyflow −31.8% / daily −29.1%）。
        # 判据不成立（含 dtype 不一致导致比较不可执行）⇒ 走原路径，行为零变化。
        _sep = False
        if (
            keys is not None
            and sort_by is not None
            and sort_by in keys
            and sort_by in existing.columns
            and sort_by in new_df.columns
        ):
            try:
                e_hi = existing[sort_by].max()
                e_lo = existing[sort_by].min()
                n_lo = new_df[sort_by].min()
                n_hi = new_df[sort_by].max()
                if not (pd.isna(e_hi) or pd.isna(n_lo) or pd.isna(e_lo) or pd.isna(n_hi)):
                    _sep = bool(n_lo > e_hi) or bool(n_hi < e_lo)  # 追加 / 补历史
            except Exception as exc:
                print(
                    f"[common.parquet_store] 区间比较失败（不启用快路径）: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                _sep = False  # 比较不可执行 ⇒ 不启用快路径
        # 既有去重基准（keep=keep 与合并路径的保留方向一致；行数两种 keep 相同）
        if keys is None:
            existing_uniq_df = existing.drop_duplicates()
        else:
            existing_uniq_df = existing.drop_duplicates(subset=keys, keep=keep)
        existing_uniq = len(existing_uniq_df)
        n_existing_dup = len(existing) - existing_uniq

        if _sep:
            # 值域不相交：两侧各自去重后直接拼接，不再做第二次全列去重
            new_uniq_df = new_df.drop_duplicates(subset=keys, keep=keep)
            combined = pd.concat([existing_uniq_df, new_uniq_df], ignore_index=True)
        else:
            combined = pd.concat([existing, new_df], ignore_index=True)
            combined = combined.drop_duplicates(subset=keys, keep=keep)
        if sort_by and sort_by in combined.columns:
            combined = combined.sort_values(sort_by)
        combined = combined.reset_index(drop=True)

        added = len(combined) - existing_uniq  # ← 改这一行（DB-R10b）
        if added <= 0:
            if keys is None:
                # 全列判重：去重后行数不增 ⇒ 逐列必然相同（无需比较）
                return False, 0
            # 注：combined ⊇ dedup(existing) 恒成立 ⇒ added<=0 时必有
            #     len(combined)==existing_uniq，原"行数减少"分支已成死代码，删除。
            if not _values_changed(existing, combined, keys):
                return False, 0
            # 值修正：按既有列序落盘；added 如实为 0（行数未增，
            # 但 changed=True 让调用方的"已更新"计数如实反映）
            if n_existing_dup:
                # R10b-1c：既有重复被顺手折叠 ⇒ 必须显式告知，不许静默删行
                print(
                    f"  [去重] {os.path.basename(path)}: 既有 {n_existing_dup:,} 行"
                    f"重复已按 {keys} 折叠（本次新增 0 行）"
                )
            if set(combined.columns) == set(existing.columns):
                combined = combined[list(existing.columns)]
            _atomic_write_parquet(combined, path, schema=schema)
            _invalidate_reader_cache(path)
            return True, 0

        if n_existing_dup:
            # 本次写入会把既有重复行一并折叠 —— 必须显式告知，不许静默
            print(
                f"  [去重] {os.path.basename(path)}: 既有 {n_existing_dup:,} 行"
                f"重复已按 {keys} 折叠（本次新增 {added:,} 行）"
            )
        # 列顺序与既有文件对齐，保持文件结构稳定
        if set(combined.columns) == set(existing.columns):
            combined = combined[list(existing.columns)]
        _atomic_write_parquet(combined, path, schema=schema)
        _invalidate_reader_cache(path)  # 写后失效读取缓存
        return True, added

    # 新文件
    df = new_df
    if sort_by and sort_by in df.columns:
        df = df.sort_values(sort_by)
    df = df.reset_index(drop=True)
    ensure_dir(os.path.dirname(os.path.abspath(path)))
    _atomic_write_parquet(df, path)
    _invalidate_reader_cache(path)
    return True, len(df)


class LayoutGuardError(RuntimeError):
    """试图用 by_code 写入器写按年分区的表 —— 会静默破坏布局。"""


def _assert_by_code_target(dir_path):
    """运行时守卫: 目标目录若已是按年分区, 拒绝按标的写入。

    为什么必须硬拦而不是只在文档里写警告:
      upsert_grouped 写 {code}.parquet；若目录已是 by_year，会产生
      「年度文件 + 代码文件」混合布局 → reader.detect_layout 落到 by_code
      → read_code 找不到文件（恒空）、list_codes 返回 ["2026", ...] 这类垃圾。
      全程不报错。实证: backfill 的 by_code 写路径 + 17 个“mode=by_code
      但磁盘已迁 by_year”的表，一旦有新标的入库即触发。
    仅文档警告拦不住这类问题——必须让它在写入前就报错。
    """
    if not os.path.isdir(dir_path):
        return
    try:
        names = os.listdir(dir_path)
    except OSError:
        return
    for f in names:
        if f.endswith(".parquet") and len(f) == 12 and f[:4].isdigit():
            raise LayoutGuardError(
                f"拒绝按标的写入: {dir_path} 已是按年分区（发现 {f}）。\n"
                f"    按年分区的表请改用 upsert_by_year / YearBatchWriter。\n"
                f"    仅 stock_company（静态元数据、无日期列）适用 upsert_grouped。\n"
                f"    确需混写请显式传 allow_mixed=True（后果自负）。"
            )


def upsert_grouped(
    df,
    dir_path,
    key_col="ts_code",
    subset="trade_date",
    sort_by="trade_date",
    on_error=None,
    allow_mixed=False,
):
    """按 key_col 分组，逐代码合并写入 dir_path/{code}.parquet。

    ⚠ 使用前先确认目标表的布局（2026-09-17 全库已统一为按年分区）：
      本函数是 **by_code 布局** 的写入器，对已迁移为 by_year 的表使用它会
      在年度目录里凭空生成数千个小文件，并把 reader 的布局探测打回 by_code
      （表现为下游读数全面降级，且不报错）。
      已迁移的表请改用 upsert_by_year / YearBatchWriter。
      全库唯一仍适用本函数的表：stock_company（一标一行的静态元数据）。

    参数:
        df: 全市场当日/区间数据（含 key_col 列）
        dir_path: 目标目录
        key_col: 分组列（文件名来源）
        subset: 行去重主键
        sort_by: 排序列
        on_error: 可选回调 on_error(code, exception)
        allow_mixed: 默认 False —— 目标目录已是按年分区时**报错拒绝**。
                 这个默认值是刻意的: 混写不会立即报错, 但会让 reader
                 布局探测降级、下游读数静默变空。
    返回:
        {"processed": n, "updated": n, "new": n, "unchanged": n,
         "fail": n, "added_rows": n, "codes": n}
    """
    if df is None or len(df) == 0:
        return {
            "processed": 0,
            "updated": 0,
            "new": 0,
            "unchanged": 0,
            "fail": 0,
            "added_rows": 0,
            "codes": 0,
        }

    if not allow_mixed:
        _assert_by_code_target(dir_path)

    ensure_dir(dir_path)
    updated = new_files = fail = added_rows = 0

    # D3：目录级锁覆盖整批代码文件，避免两个实例交错读改写。
    with _dir_write_lock(dir_path):
        for code, group in df.groupby(key_col):
            fpath = os.path.join(dir_path, f"{code}.parquet")
            is_new = not os.path.exists(fpath)
            try:
                changed, added = merge_append(fpath, group, subset=subset, sort_by=sort_by)
                if is_new:
                    new_files += 1
                elif changed:
                    updated += 1
                added_rows += added
            except Exception as e:
                fail += 1
                if on_error is not None:
                    on_error(code, e)
                else:
                    print(f"  [ERROR] {code}: {e}")

    processed = updated + new_files + fail
    # unchanged = 处理成功但无新增行的既有文件
    total = int(df[key_col].nunique())
    unchanged = total - processed
    return {
        "processed": processed,
        "updated": updated,
        "new": new_files,
        "unchanged": max(unchanged, 0),
        "fail": fail,
        "added_rows": added_rows,
        "codes": total,
    }


def read_column(path, column):
    """只读单列（用于快速取最新日期等）"""
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_parquet(path, columns=[column])
        return df[column]
    except Exception as exc:
        print(
            f"[common.parquet_store] 读列失败 {path}[{column}]: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return None


# ============================================================
# 按年分区存储 (2026-09-16 新增)
# ============================================================
def upsert_by_year(df, dir_path, date_col="trade_date", subset=None, sort_by=None, on_error=None):
    """按【年份】分区写入 dir_path/{YYYY}.parquet。

    为什么需要它:
      "按日拉全市场"类接口(moneyflow / margin_detail / fut_daily ...)每天
      有数千只标的。若按 ts_code 拆成数千个小文件, 每天都要对数千个文件
      做"读→合并→写回", I/O 被放大数千倍。实测 moneyflow 只有 1 天/分钟,
      单接口需 44 小时, 完全跑不完。
      改为按年分区后, 每天只需对 1 个文件(当年)做一次读改写。

    参数:
        df:       当日/当期全市场数据
        dir_path: 目标目录
        date_col: 分区依据列(取其前4位作年份)。**该列不存在时 fail-closed 抛
                  `KeyError`**（D-03，2026-10-11 三轮架构审查订正：原 docstring
                  写「回退为单文件」、与实现不符 —— 回退会在 by_year 目录里凭空
                  生成一个单文件，把事情变成"混合布局"，且 `reader.detect_layout`
                  会判为 `single`/混合（下游读数静默降级）。本函数**只按年分区**，
                  无日期列的数据请调用方显式选择其它写入器）。
        subset:   行去重主键(None=沿用默认; "*"=全列判重)
        sort_by:  排序列
        on_error: 可选回调 on_error(year, exception)
    返回:
        {"partitions": n, "rows": n, "added": n, "fail": n}
    """
    if df is None or len(df) == 0:
        return {"partitions": 0, "rows": 0, "added": 0, "fail": 0}

    # 无日期列 → **fail-closed 抛错**（不回退单文件；D-03：注释原写"回退单文件"
    # 与实现不符 —— 回退会在按年目录里生成单文件 ⇒ 布局被判成 mixed/single，
    # 下游读数静默降级。调用方须自带日期列，或用其它写入器显式落单文件）
    if date_col not in df.columns:
        raise KeyError(f"按年分区需要列 '{date_col}', 实际列: {list(df.columns)[:8]}")

    # REQ-20261218-01 D1b-G4：full_download 的 financial4 生产写入（目录 basename=表名且位于
    # MARKET_DATA_DIR 下）在归一化写盘前捕获原始响应；失败抛 RawSnapshotError（fail-closed，
    # 此时尚未建目录/写任何分区，调用方计 save_fail 且不记断点）
    _raw_cap = None
    _tbl_name = os.path.basename(os.path.normpath(str(dir_path)))
    if _tbl_name in ("income", "balancesheet", "cashflow", "fina_indicator"):
        from fetch.raw_snapshot import financial_auto_capture

        _raw_cap = financial_auto_capture(_tbl_name, df, str(dir_path))

    ensure_dir(dir_path)
    work = df.copy()
    # ⛔ 2026-11-18（P0）：空日期必须 fail-loud，不得静默丢弃。
    #   实证因果链（cb_issue 125009.SZ）：ann_date=None → astype(str) 得 NaN
    #   （实测不是字符串 "None"）→ groupby("_year") 默认 dropna=True ⇒ 分组数 0、
    #   循环体一次都不执行 → 返回 {partitions:0, rows:N, fail:0}；调用方只看
    #   fail==0 便 cp.mark_done ⇒ 数据永久消失且零 ERROR。
    n_nodate = int(pd.isna(work[date_col]).sum())
    if n_nodate:
        raise ValueError(
            f"日期列 '{date_col}' 有 {n_nodate}/{len(df)} 行为空，无法确定年份分区；"
            f"拒绝静默丢弃（调用方不得据此记断点）"
        )
    # 年份: 兼容 YYYYMMDD 与 YYYY-MM-DD
    years = work[date_col].astype(str).str.replace("-", "", regex=False).str[:4]
    work = work.assign(_year=years)

    n_part = added = fail = 0
    # D3：目录级锁覆盖整批年份分区；merge_append 同线程重入不重复抢锁。
    with _dir_write_lock(dir_path):
        for year, group in work.groupby("_year"):
            group = group.drop(columns=["_year"])
            path = os.path.join(dir_path, f"{year}.parquet")
            try:
                if subset == "*":
                    sub = list(group.columns)
                else:
                    sub = subset or date_col
                srt = sort_by or (sub[0] if isinstance(sub, list) else sub)
                if srt not in group.columns:
                    srt = date_col
                _, add = merge_append(path, group, subset=sub, sort_by=srt)
                n_part += 1
                added += add
            except Exception as e:
                fail += 1
                if on_error is not None:
                    on_error(year, e)
                else:
                    print(f"  [ERROR] 分区 {year}: {str(e)[:80]}")

    # REQ-20261218-01 D1b-G1：full_download financial4 写盘成功（fail==0）后追加 registry 事件
    if _raw_cap is not None and fail == 0:
        try:
            from tools.db.ingest_ts import record_ingest_df

            record_ingest_df(
                _tbl_name,
                df,
                "full_download",
                batch_id=_raw_cap.get("batch_id"),
            )
        except Exception as _ing_exc:  # noqa: BLE001
            print(
                f"[WARN] ingest_registry {_tbl_name} 记录失败（不阻断）：{type(_ing_exc).__name__}: {_ing_exc}",
                file=sys.stderr,
            )

    return {"partitions": n_part, "rows": len(df), "added": added, "fail": fail}


def migrate_to_year_partitions(
    dir_path, date_col="trade_date", subset=None, key_col="ts_code", dry_run=False, backup=False
):
    """把已按 key_col 拆分的小文件合并为按年分区大表。

    安全策略(默认无损):
      1. 先读全部小文件并合并
      2. **校验合并前后总行数一致**
      3. 写入 {YYYY}.parquet
      4. 再次校验所有年份文件总行数 == 原总行数
      5. 只有第4步通过才删除原小文件
      任一步失败 → 保留原文件, 返回失败原因

    混合布局支持(2026-09-18 修复):
      目录里若**同时存在**年份文件与待合并小文件(如 margin 曾有
      margin.parquet + 2026.parquet 并存), 年份文件也必须一并读入合并。
      旧实现只读 small_files 却会覆盖 year_files → 静默丢数据
      (实证: 会丢掉 2026.parquet 里的 0916/0917 共 6 行)。
      现合并全部文件, 行数校验对全部文件生效。
      注: 若各文件间存在重复行, 去重后行数会少于原总行数, 校验失败并
      回滚(保守设计, 宁可不动也不误删)。
    """
    if not os.path.isdir(dir_path):
        return {
            "ok": False,
            "rows_before": 0,
            "rows_after": 0,
            "parts": [],
            "files_removed": 0,
            "msg": "目录不存在",
        }

    all_files = [f for f in os.listdir(dir_path) if f.endswith(".parquet")]
    # 分离: 已是年份分区文件 vs 待合并的小文件
    year_files = [f for f in all_files if len(f) == 12 and f[:4].isdigit()]
    small_files = [f for f in all_files if f not in year_files]
    if not small_files:
        return {
            "ok": True,
            "rows_before": 0,
            "rows_after": 0,
            "parts": [f[:4] for f in year_files],
            "files_removed": 0,
            "msg": "无待合并文件(已是年份分区)",
        }

    frames = []
    rows_before = 0
    bad = []
    # ⚠ 关键: 若目录里同时存在年份文件, 必须一并读入合并。
    #   否则替换阶段会用一个"只含小文件数据"的新年份文件覆盖现有年份文件,
    #   造成静默丢数据。
    to_read = small_files + year_files
    for f in to_read:
        try:
            d = pd.read_parquet(os.path.join(dir_path, f))
            frames.append(d)
            rows_before += len(d)
        except Exception as e:
            bad.append(f"{f}: {str(e)[:40]}")
    if bad:
        return {
            "ok": False,
            "rows_before": rows_before,
            "rows_after": 0,
            "parts": [],
            "files_removed": 0,
            "msg": f"读取失败 {len(bad)} 个: {bad[:3]}",
        }
    if not frames:
        return {
            "ok": False,
            "rows_before": 0,
            "rows_after": 0,
            "parts": [],
            "files_removed": 0,
            "msg": "无可读数据",
        }

    merged = pd.concat(frames, ignore_index=True)
    if date_col not in merged.columns:
        return {
            "ok": False,
            "rows_before": rows_before,
            "rows_after": 0,
            "parts": [],
            "files_removed": 0,
            "msg": f"缺少分区列 {date_col}, 实际列={list(merged.columns)[:8]}",
        }

    if dry_run:
        y = merged[date_col].astype(str).str[:4]
        return {
            "ok": True,
            "rows_before": rows_before,
            "rows_after": rows_before,
            "parts": sorted(y.unique().tolist()),
            "files_removed": 0,
            "msg": f"[DRY-RUN] 将合并 {len(to_read)} 文件"
            f"(小文件{len(small_files)}+年份文件{len(year_files)}) "
            f"→ {y.nunique()} 个年份分区",
        }

    # 写入年份分区
    tmp_dir = dir_path + "__yearnew"
    ensure_dir(tmp_dir)
    work = merged.assign(
        _year=merged[date_col].astype(str).str.replace("-", "", regex=False).str[:4]
    )
    parts = []
    for year, g in work.groupby("_year"):
        g = g.drop(columns=["_year"])
        path = os.path.join(tmp_dir, f"{year}.parquet")
        sub = list(g.columns) if subset == "*" else (subset or date_col)
        srt = sub[0] if isinstance(sub, list) else sub
        if srt not in g.columns:
            srt = date_col
        merge_append(path, g, subset=sub, sort_by=srt)
        parts.append(year)

    # 校验: 新文件总行数必须 == 原总行数
    rows_after = 0
    for f in os.listdir(tmp_dir):
        if f.endswith(".parquet"):
            rows_after += len(pd.read_parquet(os.path.join(tmp_dir, f)))

    if rows_after != rows_before:
        import shutil

        shutil.rmtree(tmp_dir, ignore_errors=True)
        return {
            "ok": False,
            "rows_before": rows_before,
            "rows_after": rows_after,
            "parts": parts,
            "files_removed": 0,
            "msg": f"行数校验失败! 原={rows_before:,} 新={rows_after:,} — 已回滚, 原文件保留",
        }

    # 校验通过 → 移动新文件到目标目录, 删除旧小文件
    import shutil

    for f in os.listdir(tmp_dir):
        shutil.move(os.path.join(tmp_dir, f), os.path.join(dir_path, f))
    shutil.rmtree(tmp_dir, ignore_errors=True)

    removed = 0
    for f in small_files:
        try:
            os.remove(os.path.join(dir_path, f))
            removed += 1
        except Exception:
            pass

    # 布局已改变（小文件→年度文件），必须失效 reader 缓存
    _invalidate_reader_cache(dir_path)

    return {
        "ok": True,
        "rows_before": rows_before,
        "rows_after": rows_after,
        "parts": sorted(parts),
        "files_removed": removed,
        "msg": f"迁移成功: {len(to_read)}文件"
        f"(小文件{len(small_files)}+年份文件{len(year_files)}) "
        f"→ {len(parts)}年份分区, {rows_before:,} 行无损",
    }


# ============================================================
# 按年批量写入器 (2026-09-17 新增)
# ============================================================
class YearBatchWriter:
    """按年分桶累积后批量落盘，减少 parquet 读改写次数。

    为什么需要它 —— 实测数据:
      按年分区下，追加"一天"的数据要对整个年份文件做
      read → concat → dedup → sort → write。该成本随文件线性增长:
          moneyflow 文件规模     单次落盘耗时
          空                     0.03s
          5 万行                 0.10s
          32 万行                0.49s
          82 万行(年末)           1.49s
      而单次网络请求仅约 0.4s —— 落盘反而成了瓶颈(3.7 倍)。
      逐天追加 N 天 = N 次 O(M) 代价；批量后只需 1 次 O(M+N)。

    用法:
        w = YearBatchWriter(dir_path, date_col="trade_date", subset="*",
                            on_flushed=lambda keys: ...)
        w.add(df, key)      # 累积；达到阈值自动 flush
        w.flush()           # 收尾

    设计要点:
      - on_flushed 回调在**每次 flush 成功后**触发, 传入
        `(done_keys, partial_keys)`：`partial_keys` 是触顶/不完整的键，
        调用方应 `mark_partial` 而非 `mark_done`（D4）。
      - 累积在内存中, 阈值按"天数"与"行数"双重控制, 避免单年缓冲过大。
    """

    def __init__(
        self,
        dir_path,
        date_col="trade_date",
        subset=None,
        sort_by=None,
        flush_days=20,
        flush_rows=500_000,
        on_flushed=None,
        on_error=None,
    ):
        self.dir_path = dir_path
        self.date_col = date_col
        self.subset = subset
        self.sort_by = sort_by
        self.flush_days = max(int(flush_days), 1)
        self.flush_rows = max(int(flush_rows), 1)
        self.on_flushed = on_flushed
        self.on_error = on_error
        self._buf = {}  # {年份: [df, ...]}
        self._keys = {}  # {年份: [(key, partial), ...]}
        self._nrows = {}  # {年份: 累积行数}
        self.flushed_frames = 0
        self.flushed_rows = 0
        self.write_fail = 0  # D4/R1：落盘失败计数（异常 + 分区 fail），供 run_target 传播

    # ---------- 内部 ----------
    def _year_of(self, df):
        y = df[self.date_col].astype(str).str.replace("-", "", regex=False).str[:4]
        u = y.unique()
        return u[0] if len(u) == 1 else None

    def _do_flush(self, year):
        # D11：**成功后才清空**该年缓冲（与 `SingleBatchWriter` 统一失败语义）
        # ——原实现在写前 pop，落盘失败即丢帧（虽不记断点，但重试窗口内的
        # 数据只能靠下次全量重拉；三套写入器语义现已一致）。
        frames = self._buf.get(year, [])
        pairs = self._keys.get(year, [])
        if not frames:
            return
        done_keys = [k for k, p in pairs if not p]
        partial_keys = [k for k, p in pairs if p]
        merged = pd.concat(frames, ignore_index=True)
        # CC-PERF-1 C3（2026-11-03）· 有条件保留，**默认不改**：
        #   此处批内全列去重与下游 `merge_append` 的去重重复。实测评测
        #   100 ms / 11 万行、去重后行数不变（111,503 → 111,503），
        #   相对单次 flush 3.16 s 仅 **3.2%**。
        #   ⚠ 但 `self.flushed_rows += len(merged)` 用的是**去重后**行数；
        #   删掉此段会让 `stat()["rows"]` 从"去重后"变"去重前"，属返回值
        #   语义变更（消费方 fetch/backfill.py:740/803 仅打印，但仍是契约）。
        #   收益太小、口径风险不小 ⇒ 本轮只登记，不改逻辑。
        if len(frames) > 1:
            merged = merged.drop_duplicates().reset_index(drop=True)
        try:
            r = upsert_by_year(
                merged,
                self.dir_path,
                date_col=self.date_col,
                subset=self.subset,
                sort_by=self.sort_by,
            )
        except Exception as e:
            # 落盘失败 → 不触发 on_flushed, 断点也不记, 下次续跑重拉
            self.write_fail += 1
            if self.on_error is not None:
                self.on_error(year, e)
            else:
                print(f"  [ERROR] 批量落盘失败 {year}: {str(e)[:80]}")
            return
        # ⚠ 2026-09-22 修复（P0）: upsert_by_year 对"某个年份分区写失败"是
        #   **不抛异常、只把 fail 计数返回**（见 parquet_store.upsert_by_year 的
        #   except 分支）。原实现忽略该返回值 → 部分年份没写进去却照样触发
        #   on_flushed → 断点被标记为完成，该批数据永不重拉。
        #   此处必须显式拦截: fail>0 一律视为整体失败。
        if r.get("fail"):
            msg = f"{r['fail']} 个年份分区写入失败（partitions={r.get('partitions')}）"
            self.write_fail += int(r.get("fail") or 1)
            if self.on_error is not None:
                self.on_error(year, RuntimeError(msg))
            else:
                print(f"  [ERROR] 批量落盘部分失败 {year}: {msg}")
            return
        # D11：落盘成功（含分区 fail=0）→ 清空该年缓冲
        self._buf.pop(year, None)
        self._keys.pop(year, None)
        self._nrows.pop(year, None)
        self.flushed_frames += 1
        self.flushed_rows += len(merged)
        if self.on_flushed is not None and (done_keys or partial_keys):
            self.on_flushed(done_keys, partial_keys)

    # ---------- 对外 ----------
    def add(self, df, key, partial=False):
        """累积一帧数据；达到阈值则自动 flush 对应年份。

        partial=True：该键的数据不完整（分页触顶），落盘后由回调
        `on_flushed(done_keys, partial_keys)` 记为 partial，下次重拉。
        """
        if df is None or len(df) == 0:
            return
        if self.date_col not in df.columns:
            # 无分区列 → **fail-closed**：upsert_by_year 会抛 KeyError，
            # 经 on_error 上报且**不记断点**（下次续跑重拉）。
            # ⚠ D-03（2026-10-11）订正：原注释写「直接走单次写入」与实现不符 ——
            #   本分支实际不会成功写入任何文件（除抛出外无副作用）。
            try:
                r = upsert_by_year(
                    df,
                    self.dir_path,
                    date_col=self.date_col,
                    subset=self.subset,
                    sort_by=self.sort_by,
                )
            except Exception as e:
                self.write_fail += 1
                if self.on_error is not None:
                    self.on_error(None, e)
                return
            # fail>0 = 有分区没写进去 → 不得记断点（同 _do_flush 说明）
            if r.get("fail"):
                self.write_fail += int(r.get("fail") or 1)
                if self.on_error is not None:
                    self.on_error(None, RuntimeError(f"{r['fail']} 个年份分区写入失败"))
                return
            if self.on_flushed is not None:
                self.on_flushed([] if partial else [key], [key] if partial else [])
            return

        year = self._year_of(df)
        if year is None:
            # 跨年数据(如区间拉取) → 不批, 直接写
            try:
                r = upsert_by_year(
                    df,
                    self.dir_path,
                    date_col=self.date_col,
                    subset=self.subset,
                    sort_by=self.sort_by,
                )
            except Exception as e:
                self.write_fail += 1
                if self.on_error is not None:
                    self.on_error(None, e)
                return
            # fail>0 = 有分区没写进去 → 不得记断点（同 _do_flush 说明）
            if r.get("fail"):
                self.write_fail += int(r.get("fail") or 1)
                if self.on_error is not None:
                    self.on_error(None, RuntimeError(f"{r['fail']} 个年份分区写入失败"))
                return
            if self.on_flushed is not None:
                self.on_flushed([] if partial else [key], [key] if partial else [])
            return

        self._buf.setdefault(year, []).append(df)
        self._keys.setdefault(year, []).append((key, bool(partial)))
        self._nrows[year] = self._nrows.get(year, 0) + len(df)

        if len(self._keys[year]) >= self.flush_days or self._nrows[year] >= self.flush_rows:
            self._do_flush(year)

    def flush(self):
        """把所有未落盘的分桶写入磁盘。"""
        for year in list(self._buf.keys()):
            self._do_flush(year)

    def stat(self):
        return {
            "frames": self.flushed_frames,
            "rows": self.flushed_rows,
            "write_fail": self.write_fail,
        }
