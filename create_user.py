"""
create_user.py —— 手动建一个读者账号（或把已有账号的密码重置掉）

为什么需要它？
  读者账号平时是走网页 /register 注册的。但有两种情况网页帮不上忙：
    1. 想直接在服务器上准备一个测试账号，不想打开浏览器点表单
    2. 密码忘了、又没绑邮箱（自助找回用不了），只能由站长在服务器上重置

用法（在项目根目录、激活虚拟环境后执行）：

    python create_user.py admin admin123

    # 也可以顺便绑一个邮箱（将来能自助找回密码）
    python create_user.py admin admin123 --email admin@example.com

    # 只看不写：先确认账号是否存在
    python create_user.py admin --check

它做的事：
  · 用户名不存在 → 新建一条（密码用和网页注册完全相同的 PBKDF2 规则哈希）
  · 用户名已存在 → 把密码重置成你给的，并顺手清掉该账号的登录限流计数
                   （否则刚重置完可能正卡在"错 5 次锁 15 分钟"里，白折腾）

⚠️ 安全提醒：
  数据库里只存哈希，脚本自己也读不回原密码。所以这个脚本是"设密码"，
  不是"查密码"——忘了就是重置，没有第二条路（这正是慢哈希的意义）。
"""

import argparse
import sys

import main
from models import SessionLocal, User


def main_run() -> int:
    parser = argparse.ArgumentParser(
        description="新建读者账号，或把已有账号的密码重置成指定值"
    )
    parser.add_argument("username", help="用户名（3–20 位中文/字母/数字/下划线/短横线）")
    parser.add_argument(
        "password",
        nargs="?",
        help="新密码（至少 6 位）。用 --check 时可以省略",
    )
    parser.add_argument("--email", default=None, help="可选：绑定邮箱")
    parser.add_argument(
        "--check",
        action="store_true",
        help="只检查这个用户名是否存在，不做任何修改",
    )
    args = parser.parse_args()

    # 用户名规则和网页注册保持一致，避免"脚本能建、网页建不了"这种割裂
    if not main.USERNAME_RE.match(args.username):
        print(f"✗ 用户名不合法：{args.username}")
        print("  要求 3–20 个字符，只能是中文、字母、数字、下划线、短横线")
        return 2

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == args.username).first()

        # 只查不改
        if args.check:
            if user:
                print(f"✓ 账号存在：id={user.id} username={user.username} email={user.email or '（未绑定）'}")
            else:
                print(f"· 账号不存在：{args.username}")
            return 0

        if not args.password:
            print("✗ 缺少密码参数。用法：python create_user.py admin admin123")
            return 2
        if len(args.password) < 6:
            print("✗ 密码至少 6 位（和网页注册的规则一致）")
            return 2

        # 每次都重新算哈希：盐是随机的，所以同一个密码两次的哈希值也不同
        password_hash = main.hash_password(args.password)

        if user:
            user.password_hash = password_hash
            if args.email:
                user.email = args.email
            db.commit()
            # 顺手清掉这个账号的登录失败计数（key 形如 login-user:admin）。
            # 不清的话，如果它正好卡在"错 5 次锁 15 分钟"里，刚重置完也登不进去。
            main.clear_failures(db, f"login-user:{args.username}")
            print(f"✓ 已重置密码：{args.username}（旧的登录锁定计数也一起清了）")
        else:
            user = User(
                username=args.username,
                password_hash=password_hash,
                email=args.email,
            )
            db.add(user)
            db.commit()
            print(f"✓ 已创建账号：{args.username}（id={user.id}）")

        print(f"  现在可以用这个账号在网站右上角「登录」里登录了")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main_run())
