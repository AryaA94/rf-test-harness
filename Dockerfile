# Harness and simulated instruments in one image.
#
#   docker build -t rftest .
#   docker run --rm -v "$PWD/out:/app/out" rftest              # 200-unit fleet + report
#   docker run --rm -p 5025:5025 -p 5026:5026 --entrypoint rftest-sim rftest \
#       --host 0.0.0.0 --serial SN0001 --lot-seed 1             # simulator only
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPLBACKEND=Agg

WORKDIR /app

# Pinned dependencies first, so editing the source does not reinstall them.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-deps . && rm -rf src

COPY specs ./specs
COPY cal ./cal

RUN useradd --create-home --uid 10001 rftest && mkdir out && chown rftest out
USER rftest

EXPOSE 5025 5026
ENTRYPOINT ["rftest"]
CMD ["fleet", "--units", "200", "--report", "out/report.html"]
