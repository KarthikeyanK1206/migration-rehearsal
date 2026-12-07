.DEFAULT_GOAL := help
DOCKER ?= docker
COMPOSE ?= $(DOCKER) compose
APP = $(COMPOSE) exec -T app
ADMIN = $(COMPOSE) exec -T db bash /mr/deploy/admin.sh
WAIT ?= 90
ARMS ?= 1,2,3
SCENARIOS ?= held-out
REPEATS ?= 3
WORKERS ?= 3
RESULTS ?= evals/results/comparison
MEMORY ?= on
CONFIRM ?= 0

.PHONY: help env up init down rehearse doctor test premise models migrate eval pilot g0b memory defense attacks report capmap generate-fixture fixture target demo clean-start
help:
	@printf '%s\n' 'env up down rehearse doctor test premise models migrate' \
	  'pilot g0b eval memory defense attacks report capmap generate-fixture' \
	  'fixture target demo clean-start (destructive; require CONFIRM=1)'

env:
	@sh scripts/bootstrap_env.sh

up:
	@$(COMPOSE) up -d --wait --wait-timeout $(WAIT) db
	@$(MAKE) --no-print-directory init
	@$(COMPOSE) up -d --build --wait --wait-timeout $(WAIT) app
	@$(COMPOSE) exec -T app python -m app.cli url

init:
	@$(ADMIN) init

down:
	@$(COMPOSE) down

rehearse:
	@$(APP) python -m app.cli rehearse

doctor:
	@$(APP) python -m app.cli doctor

models:
	@$(APP) python -m app.cli models

test:
	@$(ADMIN) test-init
	@$(APP) python -m pytest -q

premise:
	@bash scripts/premise.sh

migrate:
	@$(ADMIN) migrate

eval:
	@$(APP) python -m evals.harness run --arms "$(ARMS)" --scenarios "$(SCENARIOS)" \
	  --repeats "$(REPEATS)" --workers "$(WORKERS)" --results "$(RESULTS)" --memory "$(MEMORY)" \
	  $(if $(filter 1,$(RESUME)),--resume,)

pilot:
	@$(APP) python -m evals.harness pilot --workers "$(WORKERS)"

g0b:
	@$(APP) python -m evals.harness g0b

memory:
	@$(APP) python -m evals.harness memory

defense:
	@$(APP) python -m evals.defense

attacks:
	@$(APP) python -m evals.attacks

report:
	@$(APP) python -m evals.report "$(RESULTS)"

capmap:
	@$(COMPOSE) run --rm --no-deps --entrypoint python -v "$(CURDIR):/repo" app /repo/scripts/capmap.py /repo

generate-fixture:
	@$(COMPOSE) run --rm --no-deps --entrypoint python -v "$(CURDIR)/deploy/fixtures:/seed-out" app \
	  -m app.fixture /seed-out

fixture target demo:
	@test "$(CONFIRM)" = 1 || { printf 'confirmation_required: run make %s CONFIRM=1.\n' '$@' >&2; exit 1; }
	@$(ADMIN) $@ "$(CONFIRM)"

clean-start:
	@test "$(CONFIRM)" = 1 || { printf '%s\n' 'confirmation_required: run make clean-start CONFIRM=1.' >&2; exit 1; }
	@$(ADMIN) clean-start "$(CONFIRM)"
	@$(COMPOSE) down --volumes
