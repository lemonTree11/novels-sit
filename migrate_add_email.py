"""
migrate_add_email.py —— 给已有的 novel.db 补上 users.email 字段（一次性脚本，可重复执行）

背景和 migrate_add_cover.py 完全一样：
    Base.metadata.create_all() 只会建缺失的**表**，不会给已有表加**字段**。
    你的 novel.db 里的 users 表是阶段 15 建的，没有 email 列，
    阶段 17 的找回密码要用它，所以得先补一列。

为什么邮箱是"可空"的？
    老用户没有邮箱，加一个 NOT NULL 的列会直接失败；
    而且注册本来就不强制填邮箱（只想随便看书的人不该被拦）。

用法：
    python migrate_add_email.py
    python migrate_add_email.py --db 别的库文件.db     # 想给副本做同样的迁移

执行成功会打印实际做了什么：加了字段 / 已经存在跳过。
"""

import sqlite3
import sys
from pathlib import Path

# 数据库路径的算法和 models.py 保持一致：以脚本自身位置为基准
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB = BASE_DIR / "novel.db"


def column_exists(cursor: sqlite3.Cursor, table: str, column: str) -> bool:
    """检查某张表里有没有某一列（PRAGMA table_info 的第 2 个字段是列名）"""
    cursor.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cursor.fetchall())


def main() -> None:
    # 支持 --db 指定别的库，方便"先拿副本试一遍再动真库"
    args = sys.argv[1:]
    db_path = Path(args[args.index("--db") + 1]).resolve() if "--db" in args else DEFAULT_DB

    if not db_path.exists():
        print(f"[跳过] 没有找到 {db_path}，程序首次启动会自动建出包含 email 的新表。")
        return

    conn = sqlite3.connect(db_path)
    try:
        cursor = conn.cursor()

        # users 表本身可能还不存在（极早期的库）——那就什么都不用做
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='users'")
        if cursor.fetchone() is None:
            print("[跳过] 这个库里还没有 users 表，程序启动时会按新结构建表。")
            return

        if column_exists(cursor, "users", "email"):
            print("[跳过] users 表已经有 email 字段，不需要迁移。")
            return

        # 不写 NOT NULL：老用户没有邮箱，加上非空约束会导致迁移失败
        cursor.execute("ALTER TABLE users ADD COLUMN email VARCHAR(120)")
        conn.commit()
        print(f"[完成] 已给 {db_path.name} 的 users 表添加 email 字段。")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
