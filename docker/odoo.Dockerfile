# Odoo plus OR-Tools in a separate directory. Odoo's own Python never imports
# from /opt/solver. Only the short-lived search process does.
FROM python:3.12-slim@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f AS solver
COPY docker/requirements/solver.txt /requirements.txt
# Compiled here, because the search process may not write. It then loads in a fraction of
# the time.
RUN pip install --no-cache-dir --no-compile --only-binary=:all: --require-hashes \
        --target /opt/solver -r /requirements.txt \
    && python -m compileall -q --invalidation-mode unchecked-hash /opt/solver

FROM odoo:19.0-20261215@sha256:0b0bac1f55c6d36fbad228601eba490ba7ac819d8e08eb8c25221675ebc10de7
COPY --from=solver /opt/solver /opt/solver
ENV SHIFT_RESCUE_SOLVER_PATH=/opt/solver
