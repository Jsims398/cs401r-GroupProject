# AI for Life — infrastructure & ML platform
# Run from the repo root.
#
#   make fmt              format all Terraform files
#   make fmt-check        fail if any Terraform file is unformatted
#   make validate         terraform validate every environment (no backend, no AWS calls)
#   make check-names      fail if a module hardcodes "ai-for-life-<env>" names
#   make check-secrets    scan git history for committed credentials
#   make venv             create .venv with test dependencies (services/requirements-dev.txt)
#   make test             run the Python unit tests (moto, no AWS calls)
#   make check            all of the above checks
#
#   make local-validate   apply environments/local against LocalStack, save evidence to $(LOCAL_OUT)
#   make local-destroy    tear the LocalStack stack down
#   make e2e-model-release  invoke the dispatch Lambda on LocalStack against a GitHub stub
#   make e2e-ingest-label   upload + label flow through the LocalStack API until a promote dispatch
#   make e2e-shadow-ota     publish, trial, promote and retire a skin shadow model on LocalStack
#   make local-clean      also stop LocalStack and drop local state

INFRA_DIR  ?= infrastructure
MODULES    := $(INFRA_DIR)/modules
ENVS       := $(wildcard $(INFRA_DIR)/environments/*)
LOCAL_ENV  := $(INFRA_DIR)/environments/local
LOCAL_OUT  ?= docs/evidence/localstack-output.txt
PROJECT    := ai-for-life
VENV_PY    := $(if $(wildcard .venv/Scripts/python.exe),.venv/Scripts/python.exe,.venv/bin/python)

.PHONY: fmt fmt-check validate check-names check-secrets check \
        local-validate local-destroy local-clean e2e-model-release e2e-ingest-label e2e-shadow-ota

fmt:
	terraform fmt -recursive $(INFRA_DIR)

fmt-check:
	terraform fmt -check -recursive $(INFRA_DIR)

validate:
	@set -e; for env in $(ENVS); do \
	  if ls $$env/*.tf >/dev/null 2>&1; then \
	    echo "== validate $$env =="; \
	    terraform -chdir=$$env init -backend=false -input=false -no-color >/dev/null; \
	    terraform -chdir=$$env validate -no-color; \
	  fi; \
	done

check-names:
	@if grep -rnE '"$(PROJECT)-(dev|local|prod)' $(MODULES) 2>/dev/null; then \
	  echo 'FAIL: hardcoded names above - build names from var.project and var.environment'; exit 1; \
	else \
	  echo "OK: no hardcoded names in $(MODULES)"; \
	fi

check-secrets:
	@bash scripts/check-secrets.sh

venv:
	python -m venv .venv
	@P=.venv/bin/python; [ -x .venv/Scripts/python.exe ] && P=.venv/Scripts/python.exe; $$P -m pip install -q -r services/requirements-dev.txt

test:
	@test -x $(VENV_PY) || { echo "Run 'make venv' first"; exit 1; }
	$(VENV_PY) -m pytest

check: fmt-check validate check-names check-secrets test

local-validate:
	@docker compose up -d --wait
	@mkdir -p $(dir $(LOCAL_OUT))
	@set -e; { \
	  echo "== AI for Life - LocalStack validation =="; \
	  echo "date: $$(date -u +%Y-%m-%dT%H:%M:%SZ)"; \
	  echo; \
	  echo "== terraform init =="; \
	  terraform -chdir=$(LOCAL_ENV) init -input=false -no-color; \
	  echo; \
	  echo "== terraform apply =="; \
	  terraform -chdir=$(LOCAL_ENV) apply -auto-approve -input=false -no-color; \
	  echo; \
	  echo "== awslocal sts get-caller-identity =="; \
	  awslocal sts get-caller-identity; \
	  for out in data_bucket_name artifacts_bucket_name; do \
	    BUCKET=$$(terraform -chdir=$(LOCAL_ENV) output -raw $$out 2>/dev/null) \
	      || { echo "ERROR: output $$out is not defined in $(LOCAL_ENV)/outputs.tf"; exit 1; }; \
	    echo; \
	    echo "== awslocal s3 ls s3://$$BUCKET/ --recursive  ($$out) =="; \
	    awslocal s3 ls s3://$$BUCKET/ --recursive; \
	  done; \
	  echo; \
	  echo "== awslocal iam list-roles ($(PROJECT)*) =="; \
	  awslocal iam list-roles --query 'Roles[?starts_with(RoleName, `$(PROJECT)`)].RoleName'; \
	  echo; \
	  echo "== awslocal kms list-aliases =="; \
	  awslocal kms list-aliases --query 'Aliases[?starts_with(AliasName, `alias/$(PROJECT)`)].AliasName'; \
	  echo; \
	  echo "== awslocal ec2 describe-vpcs =="; \
	  awslocal ec2 describe-vpcs --query 'Vpcs[*].{Id:VpcId,CIDR:CidrBlock}'; \
	  echo; \
	  echo "== awslocal ec2 describe-subnets =="; \
	  awslocal ec2 describe-subnets --query 'Subnets[*].{Id:SubnetId,AZ:AvailabilityZone,CIDR:CidrBlock}'; \
	} 2>&1 | tee $(LOCAL_OUT)
	@echo
	@echo "Saved to $(LOCAL_OUT) - commit it as evidence."

local-destroy:
	terraform -chdir=$(LOCAL_ENV) destroy -auto-approve -input=false

local-clean: local-destroy
	docker compose down
	rm -rf $(LOCAL_ENV)/.terraform $(LOCAL_ENV)/terraform.tfstate* .localstack

e2e-model-release:
	@bash scripts/e2e-model-release.sh

e2e-shadow-ota:
	@bash scripts/e2e-shadow-ota.sh

e2e-ingest-label:
	@bash scripts/e2e-ingest-label.sh
