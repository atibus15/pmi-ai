FROM mcr.microsoft.com/playwright/python:v1.58.0-noble
WORKDIR /e2e
RUN pip install --no-cache-dir "playwright==1.58.0" "pytest==8.4.*" "pytest-playwright==0.7.*"
COPY . .
CMD ["pytest", "-q", "-p", "no:cacheprovider", "--browser", "chromium"]
