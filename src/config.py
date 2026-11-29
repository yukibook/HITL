"""環境変数（.env）からの設定読込。"""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

PROJECT_ENDPOINT = os.getenv("AZURE_AI_PROJECT_ENDPOINT", "")
MODEL_DEPLOYMENT = os.getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "")
BUDGET_LIMIT = int(os.getenv("BUDGET_LIMIT", "100000"))
CHECKPOINT_DIR = Path(os.getenv("CHECKPOINT_DIR", "checkpoints"))
DEMO_USERNAME = os.getenv("DEMO_USERNAME", "")
DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "")
