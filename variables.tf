variable "region" {
  description = "阿里云地域，例如 cn-hangzhou。"
  type        = string
}

variable "access_key" {
  description = "阿里云 AccessKey ID。建议通过 TF_VAR_access_key 环境变量传入。"
  type        = string
  sensitive   = true
  default     = null
}

variable "secret_key" {
  description = "阿里云 AccessKey Secret。建议通过 TF_VAR_secret_key 环境变量传入。"
  type        = string
  sensitive   = true
  default     = null
}

variable "availability_zone" {
  description = "实例可用区，例如 cn-hangzhou-h。"
  type        = string
  default     = null
}

variable "instance_name" {
  description = "ECS 实例名称。"
  type        = string
  default     = null
}

variable "host_name" {
  description = "主机名。Linux 下可留空使用实例名。"
  type        = string
  default     = null
}

variable "image_id" {
  description = "镜像 ID，例如 aliyun_3_x64_20G_alibase_20240228.vhd。导入已有实例后请填写与现状一致的值。"
  type        = string
  default     = null
}

variable "instance_type" {
  description = "ECS 规格，例如 ecs.g7.large。"
  type        = string
  default     = null
}

variable "system_disk_category" {
  description = "系统盘类型。"
  type        = string
  default     = "cloud_essd"
}

variable "system_disk_size" {
  description = "系统盘大小，单位 GiB。"
  type        = number
  default     = 40

  validation {
    condition     = var.system_disk_size >= 20
    error_message = "system_disk_size 不能小于 20 GiB。"
  }
}

variable "system_disk_performance_level" {
  description = "ESSD 云盘 PL 等级。非 ESSD 可设为 null。"
  type        = string
  default     = null
}

variable "vswitch_id" {
  description = "已有交换机 ID。"
  type        = string
  default     = null
}

variable "vpc_id" {
  description = "已有专有网络 VPC ID。通常提供 vswitch_id 即可，vpc_id 可作为显式环境约束。"
  type        = string
  default     = null
}

variable "security_group_ids" {
  description = "已有安全组 ID 列表。"
  type        = list(string)
  default     = []

  validation {
    condition     = length(var.security_group_ids) >= 0
    error_message = "security_group_ids 必须是字符串列表。"
  }
}

variable "private_ip" {
  description = "指定私网 IP，可留空自动分配。"
  type        = string
  default     = null
}

variable "internet_max_bandwidth_out" {
  description = "公网出带宽，单位 Mbps。设为 0 则不分配公网带宽。"
  type        = number
  default     = 0

  validation {
    condition     = var.internet_max_bandwidth_out >= 0 && var.internet_max_bandwidth_out <= 100
    error_message = "internet_max_bandwidth_out 必须在 0 到 100 之间。"
  }
}

variable "internet_charge_type" {
  description = "公网计费方式。"
  type        = string
  default     = "PayByTraffic"

  validation {
    condition     = contains(["PayByTraffic", "PayByBandwidth"], var.internet_charge_type)
    error_message = "internet_charge_type 只能是 PayByTraffic 或 PayByBandwidth。"
  }
}

variable "instance_charge_type" {
  description = "实例计费方式。"
  type        = string
  default     = "PostPaid"

  validation {
    condition     = contains(["PostPaid", "PrePaid"], var.instance_charge_type)
    error_message = "instance_charge_type 只能是 PostPaid 或 PrePaid。"
  }
}

variable "period" {
  description = "包年包月购买周期。仅在 instance_charge_type=PrePaid 时生效。"
  type        = number
  default     = null
}

variable "period_unit" {
  description = "包年包月周期单位。"
  type        = string
  default     = "Month"

  validation {
    condition     = contains(["Week", "Month"], var.period_unit)
    error_message = "period_unit 只能是 Week 或 Month。"
  }
}

variable "key_name" {
  description = "SSH 密钥对名称。默认推荐留空，使用 login_username + password 登录。"
  type        = string
  default     = null
}

variable "login_username" {
  description = "登录 ECS 的默认用户名。Terraform 不直接使用该字段，仅供交互脚本和创建后验证使用。"
  type        = string
  default     = "root"
}

variable "password" {
  description = "实例密码。默认用于 username + password 登录；若设置 key_name，password 将被忽略。"
  type        = string
  sensitive   = true
  default     = null
}

variable "user_data" {
  description = "实例启动脚本。支持原始脚本或 base64 编码内容；若启用 install_docker_engine，将与 Docker 安装脚本合并后再下发。"
  type        = string
  default     = null
}

variable "install_docker_engine" {
  description = "是否在 ECS 首次启动后自动安装 Docker Engine。"
  type        = bool
  default     = true
}

variable "desired_status" {
  description = "实例目标状态。可用于启动和停止 ECS。"
  type        = string
  default     = "Running"

  validation {
    condition     = contains(["Running", "Stopped"], var.desired_status)
    error_message = "desired_status 只能是 Running 或 Stopped。"
  }
}

variable "stopped_mode" {
  description = "按量实例停止模式。StopCharging 为节省停机成本，KeepCharging 为保留资源。"
  type        = string
  default     = "KeepCharging"

  validation {
    condition     = contains(["KeepCharging", "StopCharging", "Not-applicable"], var.stopped_mode)
    error_message = "stopped_mode 只能是 KeepCharging、StopCharging 或 Not-applicable。"
  }
}

variable "operator_type" {
  description = "实例规格变更操作类型。升配用 upgrade，降配用 downgrade。"
  type        = string
  default     = "upgrade"

  validation {
    condition     = contains(["upgrade", "downgrade"], var.operator_type)
    error_message = "operator_type 只能是 upgrade 或 downgrade。"
  }
}

variable "deletion_protection" {
  description = "是否开启删除保护。"
  type        = bool
  default     = false
}

variable "force_delete" {
  description = "删除 PrePaid 实例时是否强制转按量后删除。"
  type        = bool
  default     = false
}

variable "tags" {
  description = "实例标签。"
  type        = map(string)
  default     = {}
}

variable "manage_existing_instance" {
  description = "是否以纳管已有 ECS 的方式运行。为 true 时会放宽创建阶段必填校验，便于 terraform import 后再执行变更。"
  type        = bool
  default     = false
}
