# 阿里云 ECS Terraform 管理模板

这个项目用于快速在阿里云上创建、释放、启动、停止、重启和调整 ECS 规格，也支持把已经存在的 ECS 纳入 Terraform 管理后再做配置变更。

基于官方 Terraform Provider 能力实现：

- `alicloud_instance` 支持创建和销毁 ECS。
- `status = Running/Stopped` 支持启动和停止实例。
- 修改 `instance_type`、`image_id`、`password`、`host_name`、`vswitch_id`、`private_ip` 等参数时，Provider 会在需要时自动重启实例使变更生效。
- 已存在 ECS 可以通过 `terraform import` 纳管。

## 目录结构

- `versions.tf`：Terraform 和阿里云 Provider 版本约束。
- `providers.tf`：Provider 配置。
- `main.tf`：ECS 主资源。
- `variables.tf`：可调参数。
- `outputs.tf`：实例输出。
- `terraform.tfvars.example`：参数示例。
- `Makefile`：常用操作封装。
- `ecs_manager.py`：交互式 ECS 控制台。

## 前置要求

1. 安装 Terraform 1.5 或更高版本。
2. 拥有阿里云账号以及可用的 AccessKey。
3. 已准备好目标 VPC 内的 `vswitch_id` 和 `security_group_ids`。

建议使用环境变量传递凭证，而不是写入文件：

```bash
export TF_VAR_access_key="LTAIxxxxxxxx"
export TF_VAR_secret_key="xxxxxxxx"
```

## 快速开始

1. 复制参数文件：

```bash
cp terraform.tfvars.example terraform.tfvars
```

2. 按需修改 `terraform.tfvars` 中的关键字段：

```hcl
region             = "cn-hangzhou"
availability_zone  = "cn-hangzhou-h"
instance_name      = "demo-ecs"
image_id           = "aliyun_3_x64_20G_alibase_20240228.vhd"
instance_type      = "ecs.g7.large"
vswitch_id         = "vsw-xxxxxxxxxxxxxxxxx"
security_group_ids = ["sg-xxxxxxxxxxxxxxxxx"]
login_username     = "root"
password           = "ChangeMe_123456!"
desired_status     = "Running"
```

3. 初始化并创建：

```bash
make init
make plan
make apply
```

如果你希望先看账号下已经存在的 ECS，再通过交互菜单执行新建、更新、启动、停止、重启或释放，可以直接运行：

```bash
make console
```

交互控制台支持：

- 先按地域查询已有 ECS 及其运行状态
- 菜单选择动作：新建、更新、启动、停止、重启、释放
- 提供模板管理菜单，可查看、新建、复制、删除 ECS 创建模板
- 停止 ECS 时明确选择 `普通停机模式` 或 `节省停机模式`
- 新建 ECS 时先选择 `按模板创建` 或 `按提示自定义创建`
- 模板创建时会一次展示默认值；确认无误可直接创建，需要调整时可按编号修改单项默认值
- 新建 ECS 在真正执行前会输出创建摘要，确认无误后再进入 `plan/apply`
- 根据所选动作逐项提示你输入需要的信息
- 自动执行 `terraform import / plan / apply / destroy`

说明：

- 查询已有 ECS 使用的是阿里云 Terraform Provider 的 `alicloud_instances` 数据源。
- 对已有 ECS 的更新、启动、停止、重启、释放，脚本会先自动 `import` 到当前 Terraform 项目，再执行后续操作。
- 当前模板仍然是一套单资源模型，因此一次交互流程只管理一个被选中的 ECS。
- 如果本地 state 当前已经跟踪了一台旧 ECS，而你又进入“新建 ECS”流程，控制台会自动把旧绑定从本地 state 中移除；这不会删除云上实例，只是避免旧实例干扰新建流程。
- 模板配置位于 `ecs_templates.json`，现在分为 `spec_templates` 和 `environment_templates` 两层。
- `spec_templates` 负责规格、系统盘、带宽、停机模式等业务规格默认值。
- `environment_templates` 负责地域、可用区、VPC、镜像、交换机、安全组、默认用户名和密码等环境默认值。
- 也可以直接在交互控制台里进入 `模板管理` 菜单维护这些模板，修改会自动写回 `ecs_templates.json`。

## 网络与 Docker

- 对 `alicloud_instance` 来说，`vpc_id` 是可选参数；如果你已经提供 `vswitch_id`，通常不需要再单独填写 `vpc_id`。不过为了让环境模板更清晰，当前项目支持把 `vpc_id` 作为可选环境字段一起保存。
- 当前模板默认启用 `install_docker_engine = true`。新建 ECS 时，Terraform 会通过 `user_data` 在实例首次启动后自动安装 Docker Engine。
- 如果你自己传了 `user_data`，项目会把你的脚本和 Docker 安装脚本合并后一起下发。
- 新建 ECS 默认使用 `login_username + password` 登录。`login_username` 仅用于交互脚本和 Docker 验证；真正设置到 ECS 上的是 `password`。
- 创建成功后，如果启用了 Docker 自动安装，控制台会优先使用公网 IP 通过 SSH 执行 `docker --version` 验证；没有公网 IP 时，会提示你输入堡垒机转发地址或其他可 SSH 访问地址。

## 常用操作

### 1. 创建 ECS

```bash
make apply
```

### 2. 停止 ECS

```bash
make stop
```

如果你希望按量实例停机后尽量节省费用，可以把 `stopped_mode` 改成：

```hcl
stopped_mode = "StopCharging"
```

说明：

- `KeepCharging`：标准停机，保留资源，通常更容易再次启动。
- `StopCharging`：经济停机，可能释放部分资源，重新启动时可能受库存影响。

### 3. 启动 ECS

```bash
make start
```

### 4. 重启 ECS

```bash
make reboot
```

这里的重启是用 Terraform 做两次状态收敛：

1. 先把实例切到 `Stopped`
2. 再切回 `Running`

这样不依赖额外 CLI，适合把操作流程保持在 Terraform 体系内。

### 5. 修改 ECS 配置

直接修改 `terraform.tfvars` 后重新执行：

```bash
make plan
make apply
```

也可以临时覆盖某些变量，不改文件直接执行：

```bash
make apply EXTRA_ARGS='-var instance_type=ecs.g7.xlarge'
make apply EXTRA_ARGS='-var internet_max_bandwidth_out=20'
make apply EXTRA_ARGS='-var operator_type=downgrade -var instance_type=ecs.g7.large'
```

常见修改项：

- 改规格：`instance_type = "ecs.g7.xlarge"`
- 降规格：把 `operator_type = "downgrade"` 后再执行 `make apply`
- 改公网带宽：`internet_max_bandwidth_out = 20`
- 改主机名：`host_name = "new-host"`
- 改密码：`password = "YourPassword123"`
- 改启动状态：`desired_status = "Stopped"` 或 `Running`

注意：

- 某些字段变更会触发实例重启，这是阿里云 Provider 的预期行为。
- 规格降配时必须显式设置 `operator_type = "downgrade"`，否则可能失败。

### 6. 释放 ECS

```bash
make release
```

这会执行 `terraform destroy`，销毁当前 Terraform 状态中的实例。

## 纳管已有 ECS

如果 ECS 已经存在，希望后续通过 Terraform 改规格、停止、启动或统一管理，可以这样做：

1. 先把 `terraform.tfvars` 填成和现有实例尽量一致的配置。

最少建议核对这些字段：

- `region`
- `availability_zone`
- `instance_name`
- `image_id`
- `instance_type`
- `vswitch_id`
- `security_group_ids`
- `internet_charge_type`
- `internet_max_bandwidth_out`
- `system_disk_category`
- `system_disk_size`
- `login_username` / `password`

2. 初始化：

```bash
make init
```

3. 导入已有实例：

```bash
make import IMPORT_ID=i-xxxxxxxxxxxxxxxxx
```

4. 查看差异：

```bash
make plan
```

如果导入后发现 Terraform 计划里有大量变更，先不要急着 `apply`，先把 `terraform.tfvars` 补齐到与现有实例一致，再执行。

## 变量说明

核心变量如下：

- `region`：地域
- `availability_zone`：可用区
- `instance_name`：实例名称
- `image_id`：镜像 ID
- `instance_type`：实例规格
- `vswitch_id`：交换机 ID
- `security_group_ids`：安全组 ID 列表
- `login_username` / `password`：默认登录方式；如需密钥对，可设置 `key_name`
- `desired_status`：`Running` 或 `Stopped`
- `stopped_mode`：按量停机模式
- `operator_type`：规格调整类型，`upgrade` 或 `downgrade`
- `force_delete`：强制删除包年包月实例时使用

## 推荐工作方式

新建实例：

1. 配好 `terraform.tfvars`
2. `make init`
3. `make apply`

管理已有实例：

1. 先按现状补齐 `terraform.tfvars`
2. `make init`
3. `make import IMPORT_ID=i-xxx`
4. `make plan`
5. 确认无误后 `make apply`

日常启停：

- 启动：`make start`
- 停止：`make stop`
- 重启：`make reboot`

## 已知限制

- 这个模板默认只管理一个 ECS。如果你需要批量管理多台实例，建议把当前结构改成模块化后用 `for_each` 实例化。
- 导入已有 ECS 时，Terraform 仍然需要你提供与现状匹配的配置，否则首次 `plan/apply` 可能出现非预期变更。
- `make reboot` 本质上是两次 `apply`，不是云控制台里的单次“重启实例” API。

## 参考

- [Terraform Registry: alicloud_instance](https://registry.terraform.io/providers/aliyun/alicloud/latest/docs/resources/instance)
- [阿里云文档：使用 Terraform 创建 ECS 实例](https://www.alibabacloud.com/help/en/terraform/create-an-ecs-instance)
