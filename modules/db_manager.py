"""
电商经营日报 —— 数据库管理模块
================================
使用 Python 原生 sqlite3 + pandas，实现:
  - CSV → SQLite 一键建库
  - 日期索引加速按日查询
  - 安全的事务管理
"""

import logging
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

# 项目根目录
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import (
    FIELD_MAPPING,
    FILE_UPLOAD_CONFIG,
    DATA_PROCESSING_CONFIG,
    REQUIRED_COLUMNS,
    NUMERIC_COLUMNS,
    DATE_COLUMNS,
)

logging.basicConfig(
    level=logging.INFO,
    format="[%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)


# ============================================================================
# 上下文管理器：自动提交 / 回滚
# ============================================================================

@contextmanager
def _transaction(conn: sqlite3.Connection):
    """事务上下文管理器 — 异常时自动回滚。"""
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ============================================================================
# DatabaseManager
# ============================================================================

class DatabaseManager:
    """
    SQLite 数据库管理器。

    用法:
        db = DatabaseManager("data/ecommerce.db")
        db.init_db_from_csv("data/mock/ecommerce_mock_data.csv")
        df = db.query_by_date("2026-06-01", "2026-06-07")
    """

    # 表名
    TABLE_NAME = "daily_orders"

    # 建表 SQL 模板（各字段类型）
    COLUMN_DEFS: Dict[str, str] = {
        "order_id":      "TEXT NOT NULL",
        "order_time":    "TIMESTAMP NOT NULL",
        "product_name":  "TEXT",
        "category":      "TEXT",
        "quantity":      "INTEGER DEFAULT 1",
        "amount":        "REAL DEFAULT 0.0",
        "cost":          "REAL DEFAULT 0.0",
        "channel":       "TEXT",
        "is_refund":     "INTEGER DEFAULT 0",    # 0=False, 1=True
        "refund_amount": "REAL DEFAULT 0.0",
        "shop":          "TEXT",
    }

    # 建库时创建的索引（列名, 索引名后缀）
    INDEXES: List[tuple] = [
        ("order_time",  "idx_order_time"),
        ("order_id",    "idx_order_id"),
        ("channel",     "idx_channel"),
        ("shop",        "idx_shop"),
    ]

    # 表达式索引：对 DATE(order_time) 建索引，加速按日查询
    EXPR_INDEXES: List[tuple] = [
        ("DATE(order_time)", "idx_date_order_time"),
    ]

    def __init__(self, db_path: str = "data/ecommerce.db"):
        """
        Parameters
        ----------
        db_path : str
            SQLite 数据库文件路径（不存在则自动创建）。
        """
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    # ---- 连接 ----

    def _connect(self) -> sqlite3.Connection:
        """创建数据库连接。"""
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("PRAGMA journal_mode=WAL")           # 写前日志，并发友好
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")           # 5 秒忙等
        return conn

    # ---- 建表 ----

    def _create_table(self, conn: sqlite3.Connection) -> None:
        """创建 daily_orders 表（如果不存在）。"""
        col_sql = ",\n    ".join(
            f"{col} {dtype}" for col, dtype in self.COLUMN_DEFS.items()
        )
        ddl = (
            f"CREATE TABLE IF NOT EXISTS {self.TABLE_NAME} (\n"
            f"    id INTEGER PRIMARY KEY AUTOINCREMENT,\n"
            f"    {col_sql}\n"
            f")"
        )
        conn.execute(ddl)
        logger.info(f"表 '{self.TABLE_NAME}' 就绪")

    # ---- 建索引 ----

    def _create_indexes(self, conn: sqlite3.Connection) -> None:
        """为高频查询列创建索引（含表达式索引加速按日查询）。"""
        for col_name, idx_name in self.INDEXES:
            full_idx_name = f"{idx_name}_{self.TABLE_NAME}"
            sql = (
                f"CREATE INDEX IF NOT EXISTS {full_idx_name} "
                f"ON {self.TABLE_NAME} ({col_name})"
            )
            conn.execute(sql)

        # 表达式索引：DATE(order_time) 让按日查询走索引而非全表扫描
        for expr, idx_name in self.EXPR_INDEXES:
            full_idx_name = f"{idx_name}_{self.TABLE_NAME}"
            sql = (
                f"CREATE INDEX IF NOT EXISTS {full_idx_name} "
                f"ON {self.TABLE_NAME} ({expr})"
            )
            conn.execute(sql)

        all_indexes = [name for _, name in self.INDEXES + self.EXPR_INDEXES]
        logger.info(f"索引已创建: {all_indexes}")

    # ---- 建视图（日期维度）----

    def _create_views(self, conn: sqlite3.Connection) -> None:
        """创建日期维度的便捷视图。"""
        view_sql = f"""
        CREATE VIEW IF NOT EXISTS v_daily_summary AS
        SELECT
            DATE(order_time)        AS report_date,
            COUNT(DISTINCT order_id) AS total_orders,
            SUM(amount)              AS total_sales,
            SUM(amount - cost)       AS gross_profit,
            SUM(CASE WHEN is_refund = 1 THEN refund_amount ELSE 0 END) AS total_refunds,
            COUNT(DISTINCT CASE WHEN is_refund = 1 THEN order_id END)  AS refund_orders,
            ROUND(
                CAST(COUNT(DISTINCT CASE WHEN is_refund = 1 THEN order_id END) AS REAL)
                / NULLIF(COUNT(DISTINCT order_id), 0) * 100, 2
            ) AS refund_rate_pct
        FROM {self.TABLE_NAME}
        GROUP BY DATE(order_time)
        """
        conn.execute(view_sql)
        logger.info("视图 'v_daily_summary' 就绪")

    # ---- CSV → SQLite 一键迁移 ----

    def init_db_from_csv(
        self,
        csv_path: str,
        if_exists: str = "replace",
    ) -> Dict[str, int]:
        """
        读取 CSV 文件，清洗无效空行，写入 SQLite。

        Parameters
        ----------
        csv_path : str
            CSV 文件路径。
        if_exists : str
            "replace" → 删表重建；"append" → 追加（默认 replace）。

        Returns
        -------
        dict
            {
                "csv_rows":     int,   # CSV 原始行数
                "valid_rows":   int,   # 清洗后有效行数
                "inserted_rows": int,  # 实际写入行数
                "db_size_kb":   float, # 数据库文件大小
            }
        """
        csv_path = Path(csv_path)
        if not csv_path.exists():
            raise FileNotFoundError(f"CSV 文件不存在: {csv_path}")

        # ---- Step 1: 读取 CSV ----
        df = self._read_csv(csv_path)
        raw_rows = len(df)
        logger.info(f"读取 CSV: {raw_rows} 行 × {len(df.columns)} 列")

        # ---- Step 2: 列名校验与映射 ----
        df = self._validate_and_map_columns(df)

        # ---- Step 3: 清洗无效空行 ----
        df = self._clean_invalid_rows(df)
        valid_rows = len(df)
        dropped = raw_rows - valid_rows
        if dropped > 0:
            logger.warning(f"丢弃无效空行: {dropped} 行")
        logger.info(f"有效行数: {valid_rows}")

        # ---- Step 4: 类型转换 ----
        df = self._cast_types(df)

        # ---- Step 5: 写入 SQLite ----
        with _transaction(self._connect()) as conn:
            if if_exists == "replace":
                conn.execute(f"DROP TABLE IF EXISTS {self.TABLE_NAME}")

            self._create_table(conn)

            df.to_sql(
                self.TABLE_NAME,
                conn,
                if_exists="append",
                index=False,
                method="multi",
                chunksize=500,
            )

            # 建索引 & 视图
            self._create_indexes(conn)
            self._create_views(conn)

        db_size = self.db_path.stat().st_size / 1024

        summary = {
            "csv_rows": raw_rows,
            "valid_rows": valid_rows,
            "inserted_rows": valid_rows,
            "db_size_kb": round(db_size, 1),
        }

        logger.info(
            f"建库完成: {valid_rows} 行 → {self.db_path} "
            f"({summary['db_size_kb']:.1f} KB)"
        )
        return summary

    # ---- 内部方法 ----

    def _read_csv(self, path: Path) -> pd.DataFrame:
        """读取 CSV，自动探测编码。"""
        encodings = FILE_UPLOAD_CONFIG["encoding_attempts"]
        last_err = None
        for enc in encodings:
            try:
                return pd.read_csv(path, encoding=enc)
            except (UnicodeDecodeError, UnicodeError) as e:
                last_err = e
                continue
        raise ValueError(f"无法解码 CSV: {last_err}")

    def _validate_and_map_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """验证必填列存在，并将中文列名映射为英文。"""
        existing = set(df.columns)
        missing = [c for c in REQUIRED_COLUMNS if c not in existing]
        if missing:
            raise ValueError(
                f"CSV 缺少必填列: {missing}。当前列: {list(df.columns)}"
            )

        # 只映射文件中实际存在的列
        mapping = {cn: en for cn, en in FIELD_MAPPING.items() if cn in existing}
        df = df.rename(columns=mapping)
        logger.info(f"列名映射: {len(mapping)} 个字段")
        return df

    def _clean_invalid_rows(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        清洗无效行。

        判定为「完全无效」的条件（满足任一即丢弃）：
          1. order_id 为空 / NaN / 纯空格字符串
          2. amount 为空 / NaN
        """
        # 去除首尾空格
        for col in df.columns:
            if df[col].dtype == object:
                df[col] = df[col].astype(str).str.strip()

        before = len(df)

        # 丢弃 order_id 为空的行
        if "order_id" in df.columns:
            mask_id = (
                df["order_id"].isna()
                | (df["order_id"] == "")
                | (df["order_id"] == "nan")
                | (df["order_id"] == "None")
            )
            df = df[~mask_id]

        # 丢弃 amount 为空的行
        if "amount" in df.columns:
            df["amount"] = pd.to_numeric(df["amount"], errors="coerce")
            df = df[df["amount"].notna()]

        # 丢弃整行全为空的行
        df = df.dropna(how="all")

        df = df.reset_index(drop=True)

        dropped = before - len(df)
        if dropped > 0:
            logger.info(f"清洗掉无效行: {dropped}")

        return df

    def _cast_types(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        对数据库列做最终类型转换。

        - 数值列 → float/int
        - 日期列 → datetime
        - 布尔列 → int (0/1)
        """
        df = df.copy()

        # 数值列
        for cn_col in NUMERIC_COLUMNS:
            en_col = FIELD_MAPPING.get(cn_col, cn_col)
            if en_col in df.columns:
                df[en_col] = pd.to_numeric(df[en_col], errors="coerce").fillna(0.0)

        # 日期列: 多格式解析
        time_en = FIELD_MAPPING.get("下单时间", "order_time")
        if time_en in df.columns:
            df[time_en] = pd.to_datetime(df[time_en], format="mixed", errors="coerce")
            # 无法解析的用当前时间填充（避免 NOT NULL 约束报错）
            na_count = df[time_en].isna().sum()
            if na_count > 0:
                df[time_en] = df[time_en].fillna(pd.Timestamp.now())
                logger.warning(f"日期解析失败 {na_count} 个，已填当前时间")

        # 布尔列: "是"/yes/true/1/Y → 1，其余 → 0
        refund_en = FIELD_MAPPING.get("是否退款", "is_refund")
        if refund_en in df.columns:
            df[refund_en] = df[refund_en].apply(_bool_to_int)

        # 数量列 → int
        qty_en = FIELD_MAPPING.get("数量", "quantity")
        if qty_en in df.columns:
            df[qty_en] = pd.to_numeric(df[qty_en], errors="coerce").fillna(1).astype(int)

        return df

    # ---- 公开查询方法 ----

    def query_by_date(
        self, start_date: str, end_date: str
    ) -> pd.DataFrame:
        """
        按日期范围查询订单数据（利用 order_time 索引做范围扫描）。

        Parameters
        ----------
        start_date : str
            起始日期 "YYYY-MM-DD"。
        end_date : str
            结束日期 "YYYY-MM-DD"。

        Returns
        -------
        pd.DataFrame
        """
        # 用范围查询代替 DATE() 函数包装，确保走 order_time 索引
        sql = f"""
        SELECT *
        FROM {self.TABLE_NAME}
        WHERE order_time >= ? AND order_time < DATE(?, '+1 day')
        ORDER BY order_time
        """
        with self._connect() as conn:
            return pd.read_sql_query(sql, conn, params=(start_date, end_date))

    def query_daily_summary(
        self, start_date: str, end_date: str
    ) -> pd.DataFrame:
        """按日期范围查询每日汇总（使用预定义的视图）。"""
        sql = """
        SELECT *
        FROM v_daily_summary
        WHERE report_date BETWEEN ? AND ?
        ORDER BY report_date
        """
        with self._connect() as conn:
            return pd.read_sql_query(sql, conn, params=(start_date, end_date))

    def get_table_info(self) -> Dict[str, any]:
        """获取数据库表的元信息。"""
        with self._connect() as conn:
            # 行数
            row_count = conn.execute(
                f"SELECT COUNT(*) FROM {self.TABLE_NAME}"
            ).fetchone()[0]

            # 日期范围
            date_range = conn.execute(
                f"SELECT MIN(order_time), MAX(order_time) FROM {self.TABLE_NAME}"
            ).fetchone()

            # 索引
            indexes = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                f"AND tbl_name='{self.TABLE_NAME}'"
            ).fetchall()

        return {
            "total_rows": row_count,
            "date_from": date_range[0],
            "date_to": date_range[1],
            "indexes": [i[0] for i in indexes],
            "db_file": str(self.db_path),
            "db_size_kb": round(self.db_path.stat().st_size / 1024, 1),
        }


# ============================================================================
# 辅助
# ============================================================================

def _bool_to_int(val) -> int:
    """将各种退款标记转为 0/1。"""
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)):
        return 1 if val and not pd.isna(val) else 0
    if pd.isna(val):
        return 0
    s = str(val).strip().lower()
    return 1 if s in ("是", "yes", "y", "true", "1") else 0


# ============================================================================
# 测试入口
# ============================================================================

if __name__ == "__main__":
    CSV_FILE = str(
        Path(__file__).resolve().parent.parent
        / "data" / "mock" / "ecommerce_mock_data.csv"
    )
    DB_FILE = str(
        Path(__file__).resolve().parent.parent / "data" / "ecommerce.db"
    )

    print("\n" + "=" * 60)
    print("  db_manager.py — CSV → SQLite 一键迁移")
    print("=" * 60)
    print(f"  源文件 : {CSV_FILE}")
    print(f"  目标库 : {DB_FILE}")

    t0 = time.perf_counter()

    # ---- 执行迁移 ----
    db = DatabaseManager(DB_FILE)
    result = db.init_db_from_csv(CSV_FILE)

    elapsed = time.perf_counter() - t0

    # ---- 打印结果 ----
    print("\n" + "-" * 60)
    print("  【迁移结果】")
    print("-" * 60)
    print(f"  CSV 原始行数 : {result['csv_rows']}")
    print(f"  有效行数     : {result['valid_rows']}")
    print(f"  写入行数     : {result['inserted_rows']}")
    print(f"  数据库大小   : {result['db_size_kb']} KB")
    print(f"  耗时         : {elapsed:.3f} 秒")

    # ---- 验证 ----
    print("\n" + "-" * 60)
    print("  【验证查询】")
    print("-" * 60)

    info = db.get_table_info()
    print(f"  表名         : {DatabaseManager.TABLE_NAME}")
    print(f"  总行数       : {info['total_rows']:,}")
    print(f"  日期范围     : {info['date_from']} ~ {info['date_to']}")
    print(f"  索引         : {', '.join(info['indexes'])}")

    # 按日期查询验证
    sample = db.query_daily_summary("2026-06-01", "2026-06-09")
    if not sample.empty:
        print(f"\n  近 9 天每日汇总 (v_daily_summary 视图):")
        print(f"  {'日期':<12s} {'订单数':>6s} {'销售额':>12s} {'退款率':>8s}")
        print(f"  {'-'*42}")
        for _, row in sample.iterrows():
            print(
                f"  {str(row['report_date']):<12s} "
                f"{int(row['total_orders']):>6d} "
                f"{float(row['total_sales']):>12,.2f} "
                f"{float(row['refund_rate_pct']):>7.2f}%"
            )

    # 索引使用验证
    print("\n" + "-" * 60)
    print("  【索引性能验证】")
    print("-" * 60)
    with db._connect() as conn:
        plan = conn.execute(
            f"EXPLAIN QUERY PLAN "
            f"SELECT * FROM {DatabaseManager.TABLE_NAME} "
            f"WHERE order_time >= '2026-06-01' AND order_time < DATE('2026-06-07', '+1 day')"
        ).fetchall()
        for row in plan:
            print(f"  {row}")

    print("\n" + "=" * 60)
    print("  迁移成功 — 数据库已就绪，可接 Phase C 定时任务")
    print("=" * 60 + "\n")
