ISARDVDI_SRC := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))

# Cap pytest-xdist auto workers so `-n auto` doesn't spawn one worker per core
# on high-core CI runners (= 128 threads → OOM). Override with e.g.
export PYTEST_XDIST_AUTO_NUM_WORKERS ?= 16

_docker_tty := $(if $(CI),,-it)

# ---------------------------------------------------------------------------
# Entry points
# Everything below is reachable from one of these.
# ---------------------------------------------------------------------------

.PHONY: all
all: build up test

.PHONY: ci
ci: ci-lint ci-test

.PHONY: ci-all
ci-all: ci ci-e2e

# ---------------------------------------------------------------------------
# Lint and format
# ---------------------------------------------------------------------------

.PHONY: lint
lint: lint-python lint-system-deps lint-go lint-frontend lint-old-frontend lint-protobuf lint-alloy

.PHONY: format
format: format-python format-frontend format-old-frontend

.PHONY: lint-python
lint-python:
	uv run isort --check .
	uv run black --check .

.PHONY: format-python
format-python:
	uv run isort .
	uv run black .

.PHONY: lint-system-deps
lint-system-deps:
	uv run python docker/lib/check-system-deps.py

.PHONY: lint-go
lint-go:
	@if command -v golangci-lint >/dev/null 2>&1; then \
		golangci-lint fmt --diff; \
	else \
		go tool -modfile=tools/go.mod golangci-lint fmt --diff; \
	fi

.PHONY: lint-frontend
lint-frontend: lint-frontend-format lint-frontend-lint

.PHONY: lint-frontend-format
lint-frontend-format:
	cd component/frontend && bun install --frozen-lockfile && bun run format --write=false --check

.PHONY: lint-frontend-lint
lint-frontend-lint:
	cd component/frontend && bun install --frozen-lockfile && bun run lint

.PHONY: lint-frontend-type-check
lint-frontend-type-check:
	cd component/frontend && bun install --frozen-lockfile && bun run type-check

.PHONY: format-frontend
format-frontend:
	cd component/frontend && bun install --frozen-lockfile && bun run format && bun run lint:fix

.PHONY: lint-old-frontend
lint-old-frontend:
	cd old-frontend && bun install --frozen-lockfile && bun run lint --no-fix --max-warnings 0
	sh old-frontend/tests/no-unsanitized-v-html.sh

.PHONY: format-old-frontend
format-old-frontend:
	cd old-frontend && bun install --frozen-lockfile && bun run lint --fix

.PHONY: lint-protobuf
lint-protobuf:
	buf lint
	buf breaking --against https://gitlab.com/isard/isardvdi.git

.PHONY: lint-alloy
lint-alloy:
	find . -iname "*.alloy" | xargs -n1 alloy fmt -t
	alloy validate docker/grafana-alloy

.PHONY: ci-lint
ci-lint: lint

# ---------------------------------------------------------------------------
# Testing
# Unit suites: no network, no DB. Each topic carries both flavours, the dev
# `test-*` and the `ci-test-*` the pipeline runs. The CI ones emit JUnit +
# Cobertura XML so GitLab can consume them via artifacts.reports.*, and their
# paths must match .gitlab-ci.yml byte-identical.
# ---------------------------------------------------------------------------

.PHONY: test
test: test-go test-python test-e2e

.PHONY: ci-test
ci-test: ci-test-go ci-test-python

# Python test matrix — single source of truth for both the dev (`test-*`)
# and CI (`ci-test-*`) targets. One row per workspace package:
#   name : cov-module : dir
# The uv package is always isardvdi-<name>, so it is derived, not a column.
# Both target flavours cd into the same dir, so cov-module resolves
# identically for the dev and the CI run. No member is nested inside another,
# so uv discovers the workspace root from any of them.
# Dev targets run with the dev group; CI targets run --no-dev (prod + test).
# Every Python suite is generated from this table — the operator CLIs under
# docker/storage/utils are tested from docker/storage/tests like the rest of
# the package, so storage needs no row of its own. What stays outside is what
# pytest does not run: test-go/ci-test-go, ci-test-frontend (bun), test-e2e,
# test-vmalert and test-sparsify (bash, and it needs qemu-img).
PY_PKGS := \
	apiv4:api:component/apiv4 \
	common:isardvdi_common:component/_common \
	change-handler:isardvdi_change_handler:component/change-handler \
	changefeed:isardvdi_changefeed:component/changefeed \
	socketio:isardvdi_socketio:component/socketio \
	openapi:isardvdi_openapi:component/openapi \
	notifier:notifier:notifier \
	scheduler:scheduler:scheduler \
	webapp:webapp:webapp \
	apiv4-client:isardvdi_apiv4_client_auth:component/apiv4-client \
	vpn:isardvdi_vpn:docker/vpn \
	storage:isardvdi_storage:docker/storage \
	codegen:isardvdi_codegen:docker/codegen \
	anonymize-db:anonymize_db:sysadm/anonymize-db \
	hypervisor:isardvdi_hypervisor:docker/hypervisor \
	backupninja:isardvdi_backupninja:docker/backupninja \
	engine:engine:engine

# Just the short names, in PY_PKGS order — drives the aggregate prereq lists.
PY_PKG_NAMES := $(foreach r,$(PY_PKGS),$(word 1,$(subst :, ,$(r))))

# $1 = whitespace-split row: word 1=name 2=cov-mod 3=dir
define TEST_RULE
.PHONY: test-$(word 1,$1)
test-$(word 1,$1):
	cd $(word 3,$1) && uv run --group test --package isardvdi-$(word 1,$1) pytest tests -n auto --cov=$(word 2,$1)
endef
$(foreach r,$(PY_PKGS),$(eval $(call TEST_RULE,$(subst :, ,$(r)))))

.PHONY: test-python
test-python: $(addprefix test-,$(PY_PKG_NAMES))

# ci-test-* targets generated entirely from PY_PKGS (the matrix above). No
# suite here needs a running service: the ones that assert on a real Redis live
# in testing/integration/redis/ and run against the stack.
# apiv4 needs USAGE=production at runtime; that comes from the CI job's
# `variables:` block (.gitlab-ci.yml unit-test-python), not inline here.
define CI_TEST_RULE
.PHONY: ci-test-$(word 1,$1)
ci-test-$(word 1,$1):
	uv sync --frozen --no-dev --group test --package isardvdi-$(word 1,$1)
	cd $(word 3,$1) && uv run --no-dev --group test --package isardvdi-$(word 1,$1) pytest tests -q -n auto --dist=loadfile --tb=short --junitxml=report.xml --cov=$(word 2,$1) --cov-report=term --cov-report=xml:coverage.xml
endef
$(foreach r,$(PY_PKGS),$(eval $(call CI_TEST_RULE,$(subst :, ,$(r)))))

.PHONY: ci-test-python
ci-test-python: $(addprefix ci-test-,$(PY_PKG_NAMES))

# Every package the ci-test-* rows need, minus the ones whose dependencies do
# not build in the uv image: engine pulls libvirt-python and libpci, which want
# headers it does not carry, and its suite runs in a different image anyway.
UV_WARM_PKGS := $(filter-out engine,$(PY_PKG_NAMES))

# PACKAGE_PROXY (set by some CI runners) is a package cache; a re-tagged copy of a
# cached image does not satisfy name:tag@digest, so recipes run the cached reference.
_pkg_proxy_host := $(patsubst http://%,%,$(PACKAGE_PROXY))
# $(call _pkg_pull,<cached image>,<upstream image>): leaves the one to run in $$img.
_pkg_pull = img=$(2); if [ -n "$(PACKAGE_PROXY)" ] && docker pull -q $(1) >/dev/null 2>&1; then img=$(1); fi;
_uv_ref := astral-sh/uv:0.13.13-python3.14-alpine@sha256:e45332f90ff68d9eacd5b165575c484ef339c139597423bf0b455ba08c6cd331
_uv_image := ghcr.io/$(_uv_ref)
_uv_image_cached := $(_pkg_proxy_host)/upstream/ghcr/$(_uv_ref)
# uv >= 0.13.13 (preview feature): uv.lock keeps the PyPI URLs.
_uv_proxy_vars := UV_PREVIEW_FEATURES=proxy-index \
	UV_PROXY_INDEX=gpx=$(PACKAGE_PROXY)/pypi/simple/ \
	UV_PROXY_INDEX_GPX_PROXY_FOR=https://pypi.org/simple/ \
	UV_PROXY_INDEX_GPX_ARTIFACT_BASE_URL=$(PACKAGE_PROXY)/pypi/packages/packages/
_uv_proxy_env := $(addprefix -e ,$(_uv_proxy_vars))
_uv_pick = $(call _pkg_pull,$(_uv_image_cached),$(_uv_image)) uvenv=; [ "$$img" = "$(_uv_image)" ] || uvenv="$(_uv_proxy_env)";

.PHONY: ci-warm-uv-cache
ci-warm-uv-cache:
	uv sync --frozen --no-dev --group test $(addprefix --package isardvdi-,$(UV_WARM_PKGS))
	uv sync --frozen --only-group dev

.PHONY: test-go
test-go:
	go test -race -cover ./...

.PHONY: ci-test-go
ci-test-go:
	go tool -modfile=tools/go.mod gotestsum --junitfile report.xml --format testname -- -race ./... -coverprofile coverage.full.out -covermode atomic
	# Drop the generated code from the coverage profile.
	grep -vE '^gitlab\.com/isard/isardvdi/(pkg/gen/|.*/testing_[a-z_]*_mock\.go:)' coverage.full.out > coverage.out
	go tool cover -func coverage.out | grep '^total:'
	go tool -modfile=tools/go.mod gocover-cobertura -ignore-gen-files < coverage.out > coverage.xml

# Behavioural unit tests for the vmalert storage-governor rules, under the same
# vmalert engine (MetricsQL) the stack runs. The vmalert-tool version is DERIVED
# from the runtime vmalert pin in docker-compose-parts/monitor.yml, so it cannot
# drift from what the stack runs.
.PHONY: test-vmalert
test-vmalert:
	@VER=$$(grep -oE 'victoriametrics/vmalert:v[0-9.]+' docker-compose-parts/monitor.yml | head -1 | sed 's/.*://'); \
	[ -n "$$VER" ] || { echo "cannot read vmalert pin from docker-compose-parts/monitor.yml"; exit 1; }; \
	docker run --rm -v "$$(pwd)/docker/vmalert/rules:/rules" -w /rules \
	  victoriametrics/vmalert-tool:$$VER unittest --files "/rules/*.test.yml" && \
	docker run --rm -v "$$(pwd)/check/cmd/monitor:/rules" -w /rules \
	  victoriametrics/vmalert-tool:$$VER unittest --files "/rules/*.test.yml"

.PHONY: ci-test-ovs-behaviour
ci-test-ovs-behaviour:
	python3 -m pytest testing/ovs -q --tb=short --junitxml=testing/ovs/report.xml

# The monitor gate, booted for real in front of stand-in backends, under the
# HAProxy image docker-compose-parts/monitor.yml runs it with.
.PHONY: test-monitor-gate
test-monitor-gate:
	@IMAGE=$$(sed -n '/^  isard-monitor-gate:/,/^ *image:/s/^ *image: *//p' docker-compose-parts/monitor.yml); \
	[ -n "$$IMAGE" ] || { echo "cannot read the gate image from docker-compose-parts/monitor.yml"; exit 1; }; \
	docker run --rm --entrypoint sh -v "$$(pwd)/docker/monitor-gate:/gate:ro" "$$IMAGE" /gate/tests/run.sh

# Recovery-trap suite for docker/storage/utils/sparsify. Pure bash, so pytest
# never sees it, and it needs real qcow2 images and a live lock holder: qemu-img
# and qemu-io must exist.
.PHONY: test-sparsify
test-sparsify:
	bash docker/storage/tests/test_sparsify_recover_backup.sh

.PHONY: ci-test-frontend
ci-test-frontend:
	cd component/frontend && bun install --frozen-lockfile && bun run test:unit --reporter=default --reporter=junit --outputFile=report.xml

.PHONY: ci-test-webapp-js
ci-test-webapp-js:
	for t in webapp/src/webapp/static/admin/js/tests/*.test.js; do echo "== $$t"; bun "$$t" || exit 1; done

# ---------------------------------------------------------------------------
# Integration
# Suites that need a real dependency: the stack, a redis or a rethinkdb.
# `seed-test-db` is shared with the end-to-end section below.
# ---------------------------------------------------------------------------

# The playwright and seeding images carry no /etc/localtime bind, unlike every
# product service, so without this they run in UTC. Override per install:
# `TZ=Europe/Rome make test-e2e`.
TZ ?= Europe/Madrid

# Usage:
#   make test-e2e                                          # run all specs
#   make test-e2e E2E_ARGS=tests/webapp/login.spec.js      # single spec
#   make test-e2e E2E_ARGS='tests/vue2/'                   # one directory
#   make test-e2e E2E_ARGS='--grep "should login"'         # by test name
# Seeding and the integration suite write the database directly, as admin; the
# password is expanded by the shell from the running isard-db, not by make.
_stack_rethinkdb_admin := RETHINKDB_PASSWORD="$$(docker exec isard-db printenv RETHINKDB_ADMIN_PASSWORD 2>/dev/null)"

.PHONY: seed-test-db
seed-test-db:
	$(_uv_pick) $(_stack_rethinkdb_admin) docker run $(_docker_tty) --rm $$uvenv \
	--network=isard-network \
	--volumes-from isard-storage \
	-e TZ=$(TZ) \
	-e RETHINKDB_HOST=isard-db \
	-e RETHINKDB_USER=admin -e RETHINKDB_PASSWORD \
	-e UV_PROJECT_ENVIRONMENT=/tmp/.venv \
	-e UV_CACHE_DIR=/tmp/uv-cache \
	-v "${ISARDVDI_SRC}:/src" -w /src \
	"$$img" \
	sh -c 'apk add --no-cache git qemu-img && uv run --group test --package isardvdi-testing isardvdi-populate-test-db'

.PHONY: test-integration
# The docker socket and CLI let the XML cross-check exec `virsh dumpxml` in
# isard-hypervisor through the daemon that runs the stack; without them the
# test skips. Some tests read redis in-process: the password is expanded by the
# shell, not by make, so it never reaches the job log.
_stack_redis_password := REDIS_PASSWORD="$$(docker exec isard-redis printenv REDIS_PASSWORD 2>/dev/null)"

test-integration: seed-test-db
	$(_uv_pick) $(_stack_redis_password) $(_stack_rethinkdb_admin) docker run $(_docker_tty) --rm --network=isard-network $$uvenv \
	-e UV_PROJECT_ENVIRONMENT=/tmp/.venv -e REDIS_PASSWORD -e E2E_MEDIA_URL -e ALPINE_MIRROR \
	-e RETHINKDB_USER=admin -e RETHINKDB_PASSWORD \
	-v "${ISARDVDI_SRC}:/src" -w /src \
	-v /var/run/docker.sock:/var/run/docker.sock \
	"$$img" \
	sh -c 'apk add --no-cache docker-cli && uv run --frozen --no-dev --group test --package isardvdi-testing pytest testing/integration/ -v -m real'

.PHONY: ci-test-integration
ci-test-integration: seed-test-db
	$(_uv_pick) $(_stack_redis_password) $(_stack_rethinkdb_admin) docker run $(_docker_tty) --rm --network=isard-network $$uvenv \
	-e UV_PROJECT_ENVIRONMENT=/tmp/.venv -e REDIS_PASSWORD -e E2E_MEDIA_URL -e ALPINE_MIRROR \
	-e RETHINKDB_USER=admin -e RETHINKDB_PASSWORD \
	-v "${ISARDVDI_SRC}:/src" -w /src \
	-v /var/run/docker.sock:/var/run/docker.sock \
	"$$img" \
	sh -c 'apk add --no-cache docker-cli && uv run --frozen --no-dev --group test --package isardvdi-testing pytest testing/integration/ -m real --tb=short --junitxml=testing/integration/report.xml'

# What rq's job graph really does, what a Lua script really writes: a mocked
# connection cannot report on any of it without the mock becoming the thing
# under test, so these run against a real Redis. They want that and nothing
# else, so their conftest shadows the parent's stack login and the job declares
# the one service. Point REDIS_HOST/REDIS_PORT at a local server to run them.
.PHONY: test-integration-redis
test-integration-redis:
	uv run --group test --package isardvdi-testing pytest testing/integration/redis -v

.PHONY: ci-test-integration-redis
ci-test-integration-redis:
	uv sync --frozen --no-dev --group test --package isardvdi-testing
	uv run --no-dev --group test --package isardvdi-testing pytest testing/integration/redis -q --tb=short --junitxml=testing/integration/redis/report.xml

# The dump suite runs in backupninja's own environment, because what it proves
# is what the rethinkdb driver that image ships really does: every production
# member pins the isard fork of that driver and only isardvdi-testing is on the
# PyPI build. --confcutdir keeps the parent integration conftest out of the run,
# since it imports generated apiv4 clients this environment does not carry.
# ISARD_TEST_RETHINKDB names the server; without it the suite skips.
.PHONY: test-integration-rethinkdb
test-integration-rethinkdb:
	uv run --group test --package isardvdi-backupninja pytest --confcutdir=testing/integration/rethinkdb testing/integration/rethinkdb -v

.PHONY: ci-test-integration-rethinkdb
ci-test-integration-rethinkdb:
	uv sync --frozen --no-dev --group test --package isardvdi-backupninja
	uv run --no-dev --group test --package isardvdi-backupninja pytest --confcutdir=testing/integration/rethinkdb testing/integration/rethinkdb -q --tb=short --junitxml=testing/integration/rethinkdb/report.xml

# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------

_playwright_ref := playwright:v1.65.1-noble@sha256:1507cbfc550a63a6b7396791ca4f00df17beb56342d2447b3f106c306f525579
_playwright_image := mcr.microsoft.com/$(_playwright_ref)
_playwright_image_cached := $(_pkg_proxy_host)/upstream/mcr/$(_playwright_ref)

.PHONY: test-e2e
test-e2e: seed-test-db
	cd ${ISARDVDI_SRC}/testing/e2e && bun ci
	$(call _pkg_pull,$(_playwright_image_cached),$(_playwright_image)) docker run $(_docker_tty) \
	--rm --ipc=host \
	--network=isard-network \
	-e DOCKER=1 \
	-e TZ=$(TZ) \
	-e CI \
	-e E2E_WORKERS \
	-e E2E_RETRIES \
	-e E2E_SCREENSHOT \
	-e E2E_TRACE \
	-e E2E_TIMEOUT \
	-e E2E_BASE_URL=$${E2E_BASE_URL:-https://isard-portal} \
	-e E2E_REPORTER \
	-e E2E_VIDEO \
	-e E2E_BROWSER \
	-v "${ISARDVDI_SRC}/testing/e2e:/e2e" \
	-w "/e2e" \
	"$$img" yarn playwright test $(E2E_ARGS)

.PHONY: test-e2e-frontend
test-e2e-frontend: seed-test-db
	cd ${ISARDVDI_SRC}/component/frontend && bun install --frozen-lockfile
	$(call _pkg_pull,$(_playwright_image_cached),$(_playwright_image)) docker run $(_docker_tty) \
	--rm --ipc=host \
	--network=isard-network \
	-e TZ=$(TZ) \
	-e CI \
	-e E2E_WORKERS \
	-e E2E_USER_PASSWORD \
	-e E2E_BASE_URL=$${E2E_BASE_URL:-https://isard-portal} \
	-v "${ISARDVDI_SRC}/component/frontend:/frontend" \
	-w "/frontend" \
	"$$img" sh -c 'yarn run type-check:e2e && yarn playwright test "$$@"' sh $(E2E_ARGS)

.PHONY: ci-e2e
ci-e2e: seed-test-db test-e2e

# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------

.PHONY: tidy
tidy:
	go mod tidy

.PHONY: build
build: build-cfg build-compose

.PHONY: build-cfg
build-cfg:
	bash build.sh

.PHONY: build-compose
build-compose:
	docker compose build

.PHONY: pull
pull:
	docker compose pull

.PHONY: up
up:
	@echo Makeup 💄💅💁✨
	docker compose up -d

.PHONY: down
down:
	docker compose down --remove-orphans

.PHONY: reset
reset: down up

.PHONY: setup-hooks
setup-hooks:
	git config core.hooksPath .githooks
	@echo "Git hooks installed from .githooks/"

.PHONY: shell
shell:
	docker exec -it ${CONTAINER} /bin/ash

.PHONY: shell-user
shell-user:
	docker exec -u "$$(id -u):$$(id -g)" -it ${CONTAINER} /bin/ash
