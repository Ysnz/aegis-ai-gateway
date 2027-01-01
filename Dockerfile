FROM python:3.15-slim AS runtime
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
RUN useradd --system --create-home aegis
USER aegis
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM runtime AS test
USER root
COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY pyproject.toml ./
COPY db db
COPY tests tests
COPY scripts scripts
USER aegis
# Download Temporal's dev server now, so that tests need no network.
RUN python <<EOT
import asyncio
from temporalio.testing import WorkflowEnvironment


async def main():
    await (await WorkflowEnvironment.start_local()).shutdown()


asyncio.run(main())
EOT
CMD ["pytest"]
