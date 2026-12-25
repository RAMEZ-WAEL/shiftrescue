FROM mcr.microsoft.com/playwright/python:v1.66.1-noble@sha256:1d5f6a9023d01cfbde83df74ac04bd7993bdde2ca3533ae78d1d06db8a2bc9f2
COPY docker/requirements/browser.txt /requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r /requirements.txt
ADD --checksum=sha256:e6b0ce02b84d892e2e33e403485e7f3d6c29e2be6df65daf44d89ba564139745 \
    https://registry.npmjs.org/axe-core/-/axe-core-4.14.1.tgz /tmp/axe.tgz
RUN mkdir /opt/axe && tar -xzf /tmp/axe.tgz -C /opt/axe --strip-components=1 package/axe.min.js package/LICENSE \
    && rm /tmp/axe.tgz
WORKDIR /work
