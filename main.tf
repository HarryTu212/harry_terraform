locals {
  effective_host_name = coalesce(var.host_name, var.instance_name, "ecs-host")
  use_password        = var.key_name == null && var.password != null
  normalized_user_data = var.user_data == null ? null : (
    can(base64decode(var.user_data)) ? base64decode(var.user_data) : var.user_data
  )
  docker_install_script = <<-EOT
    #!/bin/bash
    set -euxo pipefail

    LOG_FILE=/var/log/ecs-docker-install.log
    STATUS_FILE=/var/log/ecs-docker-install.status
    mkdir -p /var/log
    touch "$LOG_FILE"
    exec > >(tee -a "$LOG_FILE") 2>&1

    log() {
      printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
    }

    mark_status() {
      printf '%s\n' "$1" > "$STATUS_FILE"
    }

    trap 'mark_status failed; log "Docker install failed at line $LINENO."' ERR

    export DEBIAN_FRONTEND=noninteractive
    mark_status running
    log "Docker install script started."

    if command -v docker >/dev/null 2>&1; then
      log "Docker already exists. Enabling and restarting service."
      systemctl enable docker || true
      systemctl restart docker || systemctl start docker || true
      mark_status done
      log "Docker install skipped because docker is already installed."
      exit 0
    fi

    if command -v dnf >/dev/null 2>&1; then
      log "Detected dnf-based system. Installing Docker packages."
      dnf -y install dnf-plugins-core
      dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo || true
      dnf -y install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    elif command -v yum >/dev/null 2>&1; then
      log "Detected yum-based system. Installing Docker packages."
      yum -y install yum-utils
      yum-config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo || true
      yum -y install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    elif command -v apt-get >/dev/null 2>&1; then
      log "Detected apt-based system. Installing Docker packages."
      apt-get update -y
      apt-get install -y ca-certificates curl gnupg lsb-release
      install -m 0755 -d /etc/apt/keyrings
      if [ ! -f /etc/apt/keyrings/docker.asc ]; then
        log "Adding Docker apt repository key."
        curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
        chmod a+r /etc/apt/keyrings/docker.asc
      fi
      . /etc/os-release
      log "Adding Docker apt repository."
      echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $${VERSION_CODENAME} stable" > /etc/apt/sources.list.d/docker.list
      apt-get update -y
      apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    else
      log "Unsupported package manager, Docker Engine installation skipped."
      mark_status skipped
      exit 0
    fi

    log "Enabling docker service."
    systemctl enable docker
    log "Starting docker service."
    systemctl restart docker || systemctl start docker
    log "Docker version: $(docker --version 2>/dev/null || echo unavailable)"
    mark_status done
    log "Docker install script completed successfully."
  EOT
  effective_user_data_parts = compact([
    local.normalized_user_data,
    var.install_docker_engine ? local.docker_install_script : null,
  ])
  effective_user_data = length(local.effective_user_data_parts) > 0 ? base64encode(join("\n\n", local.effective_user_data_parts)) : null
}

resource "alicloud_instance" "ecs" {
  availability_zone = var.availability_zone
  instance_name     = var.instance_name
  host_name         = local.effective_host_name
  image_id          = var.image_id
  instance_type     = var.instance_type

  security_groups = var.security_group_ids
  vpc_id          = var.vpc_id
  vswitch_id      = var.vswitch_id
  private_ip      = var.private_ip

  system_disk_category          = var.system_disk_category
  system_disk_size              = var.system_disk_size
  system_disk_performance_level = var.system_disk_performance_level

  internet_max_bandwidth_out = var.internet_max_bandwidth_out
  internet_charge_type       = var.internet_charge_type
  instance_charge_type       = var.instance_charge_type

  period      = var.instance_charge_type == "PrePaid" ? var.period : null
  period_unit = var.instance_charge_type == "PrePaid" ? var.period_unit : null

  key_name = var.key_name
  password = local.use_password ? var.password : null
  user_data = local.effective_user_data

  status              = var.desired_status
  stopped_mode        = var.instance_charge_type == "PostPaid" ? var.stopped_mode : null
  operator_type       = var.operator_type
  deletion_protection = var.instance_charge_type == "PostPaid" ? var.deletion_protection : null
  force_delete        = var.force_delete
  tags                = var.tags

  timeouts {
    create = "20m"
    update = "30m"
    delete = "30m"
  }

  lifecycle {
    precondition {
      condition     = var.manage_existing_instance || var.key_name != null || var.password != null
      error_message = "新建 ECS 时必须至少提供 key_name 或 password 之一。"
    }

    precondition {
      condition     = var.manage_existing_instance || var.availability_zone != null
      error_message = "新建 ECS 时必须设置 availability_zone。"
    }

    precondition {
      condition     = var.manage_existing_instance || var.instance_name != null
      error_message = "新建 ECS 时必须设置 instance_name。"
    }

    precondition {
      condition     = var.manage_existing_instance || var.image_id != null
      error_message = "新建 ECS 时必须设置 image_id。"
    }

    precondition {
      condition     = var.manage_existing_instance || var.instance_type != null
      error_message = "新建 ECS 时必须设置 instance_type。"
    }

    precondition {
      condition     = var.manage_existing_instance || var.vswitch_id != null
      error_message = "新建 ECS 时必须设置 vswitch_id。"
    }

    precondition {
      condition     = var.manage_existing_instance || length(var.security_group_ids) > 0
      error_message = "新建 ECS 时至少需要提供一个 security_group_id。"
    }

    precondition {
      condition     = var.instance_charge_type == "PrePaid" ? var.period != null : true
      error_message = "instance_charge_type=PrePaid 时必须设置 period。"
    }
  }
}
