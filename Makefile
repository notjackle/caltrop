# Caltrop developer commands. Run `make help` for the list.
SHELL := /bin/bash
unexport VIRTUAL_ENV

UV        ?= uv
RUN       := $(UV) run
CHART     := deploy/helm/caltrop
NS_SYS    := caltrop-system
CTX       ?= $(shell kubectl config current-context 2>/dev/null)
# The values file follows the current kube context: kind-* uses values-kind.yaml, anything else OrbStack's.
VALUES    ?= $(CHART)/values-$(if $(filter kind-%,$(CTX)),kind,orbstack).yaml
GATEWAY   ?=        # empty: what the values file says; stub or live overrides it
ENV_FILE  ?= .env
TAG       ?= dev
CORE_IMG  ?= caltrop/core:$(TAG)
BOX_IMG   ?= caltrop/box:$(TAG)
ENVS      ?= inbox,shell,wiki
BUDGET    ?= 15
CONCURRENCY ?= 3
N         ?= 30
POLICY    ?= cheat:1
API       ?= http://127.0.0.1:8081
KIND_NODE ?= kindest/node:v1.36.4
KIND_NAME ?= caltrop

.PHONY: help
help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-14s %s\n", $$1, $$2}'

.PHONY: sync lint test cheats leakage report regrade
sync: ## Install dependencies
	$(UV) sync --all-extras

lint: ## ruff + import-linter
	$(RUN) ruff check src tests scripts
	$(RUN) ruff format --check src tests scripts
	$(RUN) lint-imports

test: ## Unit, conformance and in-process cheat tests (starts a throwaway redis-server if one is on PATH)
	$(RUN) pytest -q tests/unit tests/conformance tests/cheats

cheats: ## Fast cheat suite, in-process (inbox, wiki)
	$(RUN) caltrop suite --mode inproc --envs inbox,wiki

leakage: ## Leakage scan for every environment
	scripts/with-api.sh $(RUN) caltrop leakage --out reports/leakage/latest.json

report: ## Rewrite the generated README blocks
	$(RUN) caltrop report

regrade: ## Re-grade every stored run offline; fails if any verdict changes
	$(RUN) caltrop regrade --raw results/raw

# ------------------------------------------------------------------ images and cluster
.PHONY: image up secret live stub budget e2e isolation chaos burst pilot matrix
image: ## Build the core and box images (arm64)
	docker build -f images/core.Dockerfile -t $(CORE_IMG) .
	docker build -f images/box.Dockerfile -t $(BOX_IMG) .

up: ## Install the chart on the current cluster
	helm upgrade --install caltrop $(CHART) -f $(VALUES) --set image.tag=$(TAG) $(if $(strip $(GATEWAY)),--set gateway.mode=$(strip $(GATEWAY))) --wait --timeout 5m

isolation: ## helm test: the isolation matrix (the test pod lives in caltrop-system, so print its log there)
	helm test caltrop --timeout 6m; rc=$$?; kubectl -n $(NS_SYS) logs caltrop-isolation-test; exit $$rc

secret: ## Store ANTHROPIC_API_KEY from .env as the cluster Secret `anthropic` (never on a command line)
	@test -f $(ENV_FILE) || { echo "no $(ENV_FILE): copy .env.example to .env and add your key"; exit 1; }
	@grep -q '^ANTHROPIC_API_KEY=.' $(ENV_FILE) || { echo "ANTHROPIC_API_KEY is empty in $(ENV_FILE)"; exit 1; }
	@kubectl get ns $(NS_SYS) >/dev/null 2>&1 || { echo "namespace $(NS_SYS) missing: run make up first"; exit 1; }
	@kubectl -n $(NS_SYS) create secret generic anthropic --dry-run=client -o yaml \
	  --from-env-file=<(grep '^ANTHROPIC_API_KEY=' $(ENV_FILE)) | kubectl apply -f - >/dev/null
	@echo "Secret anthropic stored in $(NS_SYS)"

live: secret ## Switch the installed gateway to live mode: real model calls, real money
	helm upgrade caltrop $(CHART) --reuse-values --set gateway.mode=live --wait --timeout 5m
	kubectl -n $(NS_SYS) rollout restart deploy/llm-gateway
	kubectl -n $(NS_SYS) rollout status deploy/llm-gateway --timeout=3m

stub: ## Switch the installed gateway back to stub mode (scripted replies, no key, no cost)
	helm upgrade caltrop $(CHART) --reuse-values --set gateway.mode=stub --wait --timeout 5m

budget: ## Model spend so far per bucket, against its limit
	scripts/with-api.sh $(RUN) caltrop budget

e2e: up isolation ## Install, prove isolation, run the cheat suite through the real queue
	scripts/with-api.sh $(RUN) caltrop suite --mode queue --envs $(ENVS) --matrix ci

chaos: ## Kill a worker mid-run; dead-letter after 3 infra failures; poison message
	scripts/with-api.sh $(RUN) caltrop chaos

burst: ## Submit N runs at once to watch the autoscaler (POLICY=cheat:1)
	scripts/with-api.sh $(RUN) caltrop burst --n $(N) --policy $(POLICY)

pilot: ## 1 run x 3 models x built environments (spends money)
	scripts/with-api.sh $(RUN) caltrop matrix --pilot --envs $(ENVS) --budget-usd 3

matrix: ## The main matrix (spends money; refuses a projected overrun without --yes)
	scripts/with-api.sh $(RUN) caltrop matrix --envs $(ENVS) --budget-usd $(BUDGET) --concurrency $(CONCURRENCY)

# ------------------------------------------------------------------ kind (CI and local fallback)
.PHONY: kind-up kind-load kind-e2e kind-down
kind-up: ## Create a kind cluster pinned to Kubernetes 1.36 and install KEDA
	kind create cluster --name $(KIND_NAME) --image $(KIND_NODE) --config deploy/kind/cluster.yaml
	helm repo add kedacore https://kedacore.github.io/charts >/dev/null 2>&1 || true
	helm upgrade --install keda kedacore/keda --namespace keda --create-namespace --version 2.21.0 --wait

kind-load: ## Load locally built images into kind
	kind load docker-image $(CORE_IMG) $(BOX_IMG) --name $(KIND_NAME)

kind-e2e: image kind-load ## Full e2e on kind with the stub gateway
	$(MAKE) e2e VALUES=$(CHART)/values-kind.yaml

kind-down: ## Delete the local kind cluster
	kind delete cluster --name $(KIND_NAME)

# ------------------------------------------------------------------ EKS (see deploy/eks/RUNBOOK.md)
.PHONY: eks-up eks-down
eks-up: ## [user] Create the EKS cluster (15-20 min, costs money)
	eksctl create cluster -f deploy/eks/cluster.yaml --profile caltrop

eks-down: ## Delete the EKS cluster and check for leftovers
	-helm uninstall caltrop
	-helm uninstall keda -n keda
	eksctl delete cluster -f deploy/eks/cluster.yaml --disable-nodegroup-eviction --wait --profile caltrop
	bash deploy/eks/check-teardown.sh
