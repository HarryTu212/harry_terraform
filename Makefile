TF ?= terraform
TFVARS ?= terraform.tfvars
IMPORT_ID ?=
EXTRA_ARGS ?=

.PHONY: init plan apply start stop reboot release import fmt validate output console

init:
	$(TF) init $(EXTRA_ARGS)

plan:
	$(TF) plan -var-file=$(TFVARS) $(EXTRA_ARGS)

apply:
	$(TF) apply -var-file=$(TFVARS) $(EXTRA_ARGS)

start:
	$(TF) apply -auto-approve -var-file=$(TFVARS) -var desired_status=Running $(EXTRA_ARGS)

stop:
	$(TF) apply -auto-approve -var-file=$(TFVARS) -var desired_status=Stopped $(EXTRA_ARGS)

reboot:
	$(TF) apply -auto-approve -var-file=$(TFVARS) -var desired_status=Stopped $(EXTRA_ARGS)
	$(TF) apply -auto-approve -var-file=$(TFVARS) -var desired_status=Running $(EXTRA_ARGS)

release:
	$(TF) destroy -auto-approve -var-file=$(TFVARS) $(EXTRA_ARGS)

import:
	test -n "$(IMPORT_ID)"
	$(TF) import -var-file=$(TFVARS) $(EXTRA_ARGS) alicloud_instance.ecs $(IMPORT_ID)

fmt:
	$(TF) fmt -recursive $(EXTRA_ARGS)

validate:
	$(TF) validate $(EXTRA_ARGS)

output:
	$(TF) output $(EXTRA_ARGS)

console:
	python3 ecs_manager.py
