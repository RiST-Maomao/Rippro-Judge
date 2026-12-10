import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="rippro-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["JUDGE_ENABLED"] = "0"
os.environ["ADMIN_PASSWORD"] = "admin-pass"
os.environ["SECRET_KEY"] = "test-secret"
os.environ.setdefault("SANDBOX_USER", "")
