"""
migrate_add_cover.py —— 给已有的 novel.db 补上 books.cover 字段（一次性脚本，可重复执行）

为什么需要这个脚本？
    models.py 里的 Base.metadata.create_all() 只会"创建不存在的表"，
    它**不会**给已经存在的表加字段。你的 novel.db 是在加 cover 字段之前建的，
    直接跑程序会因为"表里没有 cover 列"而报 OperationalError。

    正规项目用 Alembic 做这件事（能上升、能回滚、有版本记录），
    这个学习项目用一个几十行的幂等脚本把道理讲清楚就够了。

什么叫幂等？
    跑一次、跑十次，结果都一样，不会报错也不会重复加字段。
    做法：先用 PRAGMA table_info 看一眼有没有这一列，没有才 ALTER TABLE。

用法：
    python migrate_add_cover.py

执行成功会打印实际做了什么：加了字段 / 已经存在跳过。
"""

import sqlite3
from pathlib import Path

# 数据库路径的算法和 models.py 保持一致：以脚本自身位置为基准，避免工作目录不同找到两个库
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "novel.db"


def column_exists(cursor: sqlite3.Cursor, table: str, column: str) -> bool:
    """
    检查某张表里有没有某一列。

    PRAGMA table_info(books) 会返回这张表的所有列信息，每行形如：
        (cid, name, type, notnull, dflt_value, pk)
    这里取第 2 个元素（下标 1）就是列名。
    """
    cursor.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cursor.fetchall())


def main() -> None:
    # 库文件不存在就不用迁移了：程序首次启动会按 models.py 建出带 cover 的新表
    if not DB_PATH.exists():
        print(f"[跳过] 没有找到 {DB_PATH}，程序首次启动会自动建出包含 cover 的新表。")
        return

    # sqlite3.connect 建立连接；with 语句保证无论是否出错都会提交/关闭
    conn = sqlite3.connect(DB_PATH)
    try:
        cursor = conn.cursor()

        if column_exists(cursor, "books", "cover"):
            print("[跳过] books 表已经有 cover 字段，不需要迁移。")
            return

        # ALTER TABLE ... ADD COLUMN 是 SQLite 支持的加字段语法。
        # 不写 NOT NULL：老数据没有封面，必须允许为空，否则加字段会失败。
        cursor.execute("ALTER TABLE books ADD COLUMN cover VARCHAR")
        conn.commit()
        print("[完成] 已给 books 表添加 cover 字段。")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
