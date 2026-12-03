import os

# MLflow prints a hint for coding assistants when it is imported; noise in task logs.
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
