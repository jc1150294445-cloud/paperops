"""One-time local administrator creation. Passwords are never passed as command-line arguments."""
from getpass import getpass
from sys import stdin

from app.core.db import init_db
from app.schemas.auth import NewAccount
from app.services import auth_service, access


def main():
    if not stdin.isatty():
        raise SystemExit("请在交互式终端中初始化管理员。")
    try:
        init_db()
        if auth_service.initialized():
            raise SystemExit("管理员已创建。")
        username = input("管理员用户名（3–48 位英文字母、数字、点、下划线或短横线）: ")
        password = getpass("管理员密码（12–128 个字符）: ")
        if password != getpass("确认密码: "):
            raise SystemExit("两次密码不一致。")
        body = NewAccount(username=username, password=password)
        auth_service.create(body, bootstrap=True)
        print("管理员已创建，请在控制台登录。")
    except (ValueError, access.Conflict):
        raise SystemExit("初始化失败，请检查用户名、密码长度及初始化状态。") from None
    except Exception:
        raise SystemExit("无法初始化管理员，请检查数据库连接。") from None


if __name__ == "__main__":
    main()
