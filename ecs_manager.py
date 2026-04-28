#!/usr/bin/env python3
import json
import os
import re
import shutil
import shlex
import subprocess
import sys
from copy import deepcopy
from getpass import getpass
from pathlib import Path


ROOT = Path(__file__).resolve().parent
QUERY_DIR = ROOT / ".ecs-manager" / "query"
QUERY_VARS_FILE = QUERY_DIR / "query.auto.tfvars.json"
QUERY_MAIN_FILE = QUERY_DIR / "main.tf"
INTERACTIVE_VARS_FILE = ROOT / "interactive.auto.tfvars.json"
TEMPLATES_FILE = ROOT / "ecs_templates.json"
RESOURCE_ADDRESS = "alicloud_instance.ecs"
RUNTIME_CREDENTIALS = {}

STOP_MODE_CHOICES = {
    "1": ("KeepCharging", "普通停机模式"),
    "2": ("StopCharging", "节省停机模式"),
}


class TerraformCommandError(Exception):
    def __init__(self, args, cwd, returncode, stdout="", stderr=""):
        self.args_list = list(args)
        self.cwd = cwd
        self.returncode = returncode
        self.stdout = stdout or ""
        self.stderr = stderr or ""
        super().__init__(f"terraform command failed with exit code {returncode}")

DEFAULTS = {
    "region": "cn-hangzhou",
    "availability_zone": "cn-hangzhou-h",
    "instance_name": "demo-ecs",
    "host_name": "demo-ecs",
    "image_id": "aliyun_3_x64_20G_alibase_20240228.vhd",
    "instance_type": "ecs.g7.large",
    "vswitch_id": "vsw-xxxxxxxxxxxxxxxxx",
    "vpc_id": None,
    "security_group_ids": ["sg-xxxxxxxxxxxxxxxxx"],
    "private_ip": None,
    "internet_charge_type": "PayByTraffic",
    "internet_max_bandwidth_out": 10,
    "instance_charge_type": "PostPaid",
    "period": None,
    "period_unit": "Month",
    "system_disk_category": "cloud_essd",
    "system_disk_size": 40,
    "system_disk_performance_level": "PL1",
    "key_name": None,
    "login_username": "root",
    "password": "ChangeMe_123456!",
    "user_data": None,
    "install_docker_engine": True,
    "desired_status": "Running",
    "stopped_mode": "KeepCharging",
    "operator_type": "upgrade",
    "deletion_protection": False,
    "force_delete": False,
    "tags": {"env": "dev", "project": "ecs-manager"},
    "manage_existing_instance": False,
}


QUERY_CONFIG = """
terraform {
  required_version = ">= 1.5.0"

  required_providers {
    alicloud = {
      source  = "aliyun/alicloud"
      version = "~> 1.274.0"
    }
  }
}

variable "region" {
  type = string
}

variable "access_key" {
  type      = string
  sensitive = true
}

variable "secret_key" {
  type      = string
  sensitive = true
}

provider "alicloud" {
  region     = var.region
  access_key = var.access_key
  secret_key = var.secret_key
}

data "alicloud_instances" "all" {
  enable_details = true
}

output "instances" {
  value = data.alicloud_instances.all.instances
}

output "total_count" {
  value = data.alicloud_instances.all.total_count
}
""".strip() + "\n"


def main():
    defaults = load_local_defaults()
    credentials = collect_credentials()
    set_runtime_credentials(credentials)
    ensure_query_project()
    ensure_root_init()

    regions, inventory = prompt_regions_and_query_inventory(credentials, defaults["region"])

    while True:
        print_inventory(inventory)
        action = prompt_menu()
        if action == "exit":
            print("已退出。")
            return 0
        if action == "refresh":
            regions, inventory = prompt_regions_and_query_inventory(
                credentials,
                regions[0] if regions else defaults["region"],
            )
            continue
        if action == "templates":
            manage_templates()
            continue

        try:
            if action == "create":
                config, create_context = collect_create_inputs(defaults)
                if config is None:
                    print("已取消新建。")
                    continue
                if create_context.get("mode") != "template":
                    if not confirm_create_summary(config, create_context):
                        print("已取消新建。")
                        continue
                if not prepare_state_for_new_instance():
                    continue
                if execute_apply(config) and config.get("install_docker_engine"):
                    verify_docker_engine(config)
            else:
                if not inventory:
                    print("当前查询结果为空，没有可操作的 ECS。")
                    continue

                selected = choose_instance(inventory)
                if not selected:
                    continue

                imported = import_existing_instance(selected)
                if action == "update":
                    config = collect_update_inputs(imported)
                    execute_apply(config)
                elif action == "start":
                    config = deepcopy(imported)
                    config["desired_status"] = "Running"
                    execute_apply(config)
                elif action == "stop":
                    config = deepcopy(imported)
                    config["desired_status"] = "Stopped"
                    if config.get("instance_charge_type") == "PostPaid":
                        config["stopped_mode"] = prompt_stop_mode(config.get("stopped_mode", "KeepCharging"))
                    else:
                        config["stopped_mode"] = "Not-applicable"
                    execute_apply(config)
                elif action == "reboot":
                    execute_reboot(imported)
                elif action == "release":
                    execute_destroy(imported, selected)
        except TerraformCommandError as exc:
            show_terraform_error_help(exc)
            if not prompt_bool("本次操作失败。是否返回主菜单继续", True):
                print("已退出。")
                return 1
            continue

        if not prompt_bool("是否重新查询并继续操作", True):
            print("已退出。")
            return 0
        _, inventory = prompt_regions_and_query_inventory(credentials, regions[0] if regions else defaults["region"], fixed_regions=regions)


def load_local_defaults():
    defaults = deepcopy(DEFAULTS)
    tfvars = ROOT / "terraform.tfvars"
    if not tfvars.exists():
        return defaults

    content = tfvars.read_text(encoding="utf-8")
    for key in [
        "region",
        "availability_zone",
        "instance_name",
        "host_name",
        "image_id",
        "instance_type",
        "vswitch_id",
        "vpc_id",
        "key_name",
        "login_username",
        "password",
    ]:
        value = extract_quoted_string(content, key)
        if value is not None:
            defaults[key] = value

    list_value = extract_string_list(content, "security_group_ids")
    if list_value is not None:
        defaults["security_group_ids"] = list_value

    int_value = extract_int(content, "internet_max_bandwidth_out")
    if int_value is not None:
        defaults["internet_max_bandwidth_out"] = int_value

    int_value = extract_int(content, "system_disk_size")
    if int_value is not None:
        defaults["system_disk_size"] = int_value

    bool_value = extract_bool(content, "deletion_protection")
    if bool_value is not None:
        defaults["deletion_protection"] = bool_value

    bool_value = extract_bool(content, "install_docker_engine")
    if bool_value is not None:
        defaults["install_docker_engine"] = bool_value

    return defaults


def extract_quoted_string(text, key):
    match = re.search(rf'^{re.escape(key)}\s*=\s*"([^"]*)"', text, re.MULTILINE)
    return match.group(1) if match else None


def extract_string_list(text, key):
    match = re.search(rf"^{re.escape(key)}\s*=\s*\[(.*?)\]", text, re.MULTILINE)
    if not match:
        return None
    return re.findall(r'"([^"]+)"', match.group(1))


def extract_int(text, key):
    match = re.search(rf"^{re.escape(key)}\s*=\s*(\d+)", text, re.MULTILINE)
    return int(match.group(1)) if match else None


def extract_bool(text, key):
    match = re.search(rf"^{re.escape(key)}\s*=\s*(true|false)", text, re.MULTILINE)
    if not match:
        return None
    return match.group(1) == "true"


def collect_credentials():
    access_key = (
        os.getenv("TF_VAR_access_key")
        or os.getenv("ALICLOUD_ACCESS_KEY")
        or os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID")
    )
    secret_key = (
        os.getenv("TF_VAR_secret_key")
        or os.getenv("ALICLOUD_SECRET_KEY")
        or os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET")
    )

    if not access_key:
        access_key = prompt_text("请输入阿里云 AccessKey ID")
    if not secret_key:
        secret_key = prompt_text("请输入阿里云 AccessKey Secret")

    return {"access_key": access_key, "secret_key": secret_key}


def set_runtime_credentials(credentials):
    global RUNTIME_CREDENTIALS
    RUNTIME_CREDENTIALS = {
        "TF_VAR_access_key": credentials["access_key"],
        "TF_VAR_secret_key": credentials["secret_key"],
        "ALICLOUD_ACCESS_KEY": credentials["access_key"],
        "ALICLOUD_SECRET_KEY": credentials["secret_key"],
        "ALIBABA_CLOUD_ACCESS_KEY_ID": credentials["access_key"],
        "ALIBABA_CLOUD_ACCESS_KEY_SECRET": credentials["secret_key"],
    }


def prompt_regions(default_region):
    raw = prompt_text(
        "请输入要查询的地域，多个地域用逗号分隔",
        default=default_region,
    )
    regions = [item.strip() for item in raw.split(",") if item.strip()]
    return regions or [default_region]


def prompt_regions_and_query_inventory(credentials, default_region, fixed_regions=None):
    while True:
        regions = fixed_regions or prompt_regions(default_region)
        try:
            inventory = query_inventory(regions, credentials)
            return regions, inventory
        except TerraformCommandError as exc:
            show_terraform_error_help(exc, context="query")
            if fixed_regions:
                print("刷新 ECS 列表失败。将回到地域输入重新选择。")
                fixed_regions = None
                continue
            print("地域无效或查询失败，请重新输入地域。")


def ensure_query_project():
    QUERY_DIR.mkdir(parents=True, exist_ok=True)
    if not QUERY_MAIN_FILE.exists() or QUERY_MAIN_FILE.read_text(encoding="utf-8") != QUERY_CONFIG:
        QUERY_MAIN_FILE.write_text(QUERY_CONFIG, encoding="utf-8")


def ensure_root_init():
    run_terraform(["init", "-input=false"], cwd=ROOT)


def query_inventory(regions, credentials):
    inventory = []
    for region in regions:
        payload = {
            "region": region,
            "access_key": credentials["access_key"],
            "secret_key": credentials["secret_key"],
        }
        QUERY_VARS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        run_terraform(["init", "-input=false"], cwd=QUERY_DIR)
        run_terraform(["apply", "-auto-approve", "-input=false", f"-var-file={QUERY_VARS_FILE.name}"], cwd=QUERY_DIR)
        raw = run_terraform(
            ["output", "-json", "instances"],
            cwd=QUERY_DIR,
            capture_output=True,
        )
        instances = json.loads(raw or "[]")
        for item in instances:
            item["region"] = region
            inventory.append(item)

    inventory.sort(key=lambda item: (item.get("region", ""), item.get("name") or "", item.get("id") or ""))
    return inventory


def print_inventory(inventory):
    print("\n================ 当前 ECS 列表 ================")
    if not inventory:
        print("未查询到 ECS。")
        return

    header = f"{'序号':<4} {'地域':<16} {'实例ID':<22} {'名称':<20} {'状态':<10} {'规格':<16} {'私网IP':<16} {'公网IP':<16}"
    print(header)
    print("-" * len(header))
    for index, item in enumerate(inventory, start=1):
        print(
            f"{index:<4} "
            f"{truncate(item.get('region'), 16):<16} "
            f"{truncate(item.get('id'), 22):<22} "
            f"{truncate(item.get('name'), 20):<20} "
            f"{truncate(item.get('status'), 10):<10} "
            f"{truncate(item.get('instance_type'), 16):<16} "
            f"{truncate(item.get('private_ip'), 16):<16} "
            f"{truncate(item.get('public_ip') or item.get('eip'), 16):<16}"
        )


def prompt_menu():
    print("\n请选择操作：")
    print("1. 新建 ECS")
    print("2. 更新已有 ECS")
    print("3. 启动 ECS")
    print("4. 停止 ECS")
    print("5. 重启 ECS")
    print("6. 释放 ECS")
    print("7. 刷新 ECS 列表")
    print("8. 模板管理")
    print("0. 退出")
    mapping = {
        "1": "create",
        "2": "update",
        "3": "start",
        "4": "stop",
        "5": "reboot",
        "6": "release",
        "7": "refresh",
        "8": "templates",
        "0": "exit",
    }
    while True:
        choice = input("输入编号: ").strip()
        if choice in mapping:
            return mapping[choice]
        print("无效输入，请重新选择。")


def choose_instance(inventory):
    while True:
        choice = input("请输入要操作的 ECS 序号，直接回车取消: ").strip()
        if not choice:
            return None
        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= len(inventory):
                return inventory[index - 1]
        print("序号无效，请重新输入。")


def collect_create_inputs(defaults):
    print("\n========== 新建 ECS ==========")
    config, create_context = apply_create_template_if_needed(deepcopy(defaults))
    if create_context.get("mode") == "template":
        config = review_template_create_config(config, create_context)
        return config, create_context

    config["manage_existing_instance"] = False
    config["region"] = prompt_text("region", config["region"])
    config["availability_zone"] = prompt_text("availability_zone", config["availability_zone"])
    config["instance_name"] = prompt_text("instance_name", config["instance_name"])
    config["host_name"] = prompt_text("host_name", config["host_name"])
    config["image_id"] = prompt_text("image_id", config["image_id"])
    config["instance_type"] = prompt_text("instance_type", config["instance_type"])
    config["vpc_id"] = prompt_optional_text("vpc_id（可选，通常设置 vswitch_id 即可）", config["vpc_id"])
    config["vswitch_id"] = prompt_text("vswitch_id", config["vswitch_id"])
    config["security_group_ids"] = prompt_list("security_group_ids", config["security_group_ids"])
    config["private_ip"] = prompt_optional_text("private_ip", config["private_ip"])
    config["internet_charge_type"] = prompt_choice(
        "internet_charge_type",
        ["PayByTraffic", "PayByBandwidth"],
        config["internet_charge_type"],
    )
    config["internet_max_bandwidth_out"] = prompt_int(
        "internet_max_bandwidth_out",
        config["internet_max_bandwidth_out"],
    )
    config["instance_charge_type"] = prompt_choice(
        "instance_charge_type",
        ["PostPaid", "PrePaid"],
        config["instance_charge_type"],
    )
    if config["instance_charge_type"] == "PrePaid":
        config["period_unit"] = prompt_choice("period_unit", ["Month", "Week"], config["period_unit"])
        config["period"] = prompt_int("period", config["period"] or 1)
        config["stopped_mode"] = "Not-applicable"
    else:
        config["period"] = None
        config["period_unit"] = "Month"
    config["system_disk_category"] = prompt_text("system_disk_category", config["system_disk_category"])
    config["system_disk_size"] = prompt_int("system_disk_size", config["system_disk_size"])
    config["system_disk_performance_level"] = prompt_optional_text(
        "system_disk_performance_level",
        config["system_disk_performance_level"],
    )
    config["login_username"] = prompt_text("login_username", config["login_username"])
    key_name = prompt_optional_text("key_name（可选；留空默认使用 username + password 登录，输入 - 表示清空）", config["key_name"])
    if key_name == "-":
        key_name = None
    password = None
    if not key_name:
        password = prompt_secret("password", config.get("password"))
    config["key_name"] = key_name
    config["password"] = password
    config["install_docker_engine"] = prompt_bool("install_docker_engine（自动安装 Docker Engine）", config["install_docker_engine"])
    config["desired_status"] = prompt_choice("desired_status", ["Running", "Stopped"], config["desired_status"])
    if should_prompt_stopped_mode_for_create(config):
        config["stopped_mode"] = prompt_stop_mode(config["stopped_mode"])
    else:
        config["stopped_mode"] = "KeepCharging" if config["instance_charge_type"] == "PostPaid" else "Not-applicable"
    config["deletion_protection"] = False
    config["force_delete"] = False
    config["tags"] = prompt_tags("tags", config["tags"])
    return config, create_context


def apply_create_template_if_needed(defaults):
    store = load_template_store()
    spec_templates = store["spec_templates"]
    env_templates = store["environment_templates"]
    if not spec_templates and not env_templates:
        return defaults, {
            "mode": "custom",
            "spec_template_name": None,
            "environment_template_name": None,
        }

    print("创建方式：")
    print("1. 按模板配置创建 ECS")
    print("2. 按提示自定义规格创建 ECS")
    while True:
        choice = input("输入编号 [1/2，默认 1]: ").strip() or "1"
        if choice == "1":
            config = deepcopy(defaults)
            spec_template = None
            env_template = None

            if spec_templates:
                spec_template = choose_template(spec_templates, "规格模板")
                config = merge_template(config, spec_template)
                print(f"已加载规格模板: {spec_template['name']} - {spec_template.get('description', '')}")

            if env_templates and prompt_bool("是否套用环境模板", True):
                env_template = choose_template(env_templates, "环境模板")
                config = merge_template(config, env_template)
                print(f"已加载环境模板: {env_template['name']} - {env_template.get('description', '')}")

            return config, {
                "mode": "template",
                "spec_template_name": spec_template["name"] if spec_template else None,
                "spec_template_description": spec_template.get("description", "") if spec_template else "",
                "environment_template_name": env_template["name"] if env_template else None,
                "environment_template_description": env_template.get("description", "") if env_template else "",
            }
        if choice == "2":
            return defaults, {
                "mode": "custom",
                "spec_template_name": None,
                "environment_template_name": None,
            }
        print("无效输入，请重新选择。")


def load_template_store():
    store = {"spec_templates": [], "environment_templates": []}
    if not TEMPLATES_FILE.exists():
        return store
    try:
        data = json.loads(TEMPLATES_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"模板文件解析失败，将退回自定义模式: {exc}")
        return store

    spec_templates = data.get("spec_templates")
    env_templates = data.get("environment_templates")

    # backward compatibility with the previous single-list format
    if spec_templates is None and env_templates is None:
        spec_templates = data.get("templates", [])
        env_templates = []

    store["spec_templates"] = normalize_templates(spec_templates)
    store["environment_templates"] = normalize_templates(env_templates)
    return store


def normalize_templates(templates):
    if not isinstance(templates, list):
        return []
    valid_templates = []
    for item in templates:
        if not isinstance(item, dict):
            continue
        if not item.get("name"):
            continue
        if not isinstance(item.get("values", {}), dict):
            continue
        valid_templates.append(item)
    return valid_templates


def save_template_store(store):
    payload = {
        "spec_templates": store["spec_templates"],
        "environment_templates": store["environment_templates"],
    }
    TEMPLATES_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def choose_template(templates, label="模板"):
    print(f"\n可用{label}：")
    for index, template in enumerate(templates, start=1):
        values = template.get("values", {})
        summary = []
        if values.get("instance_type"):
            summary.append(values["instance_type"])
        if values.get("region"):
            summary.append(values["region"])
        if values.get("availability_zone"):
            summary.append(values["availability_zone"])
        if values.get("system_disk_size"):
            summary.append(f"{values['system_disk_size']}GiB")
        if values.get("internet_max_bandwidth_out") is not None:
            summary.append(f"{values['internet_max_bandwidth_out']}Mbps")
        summary_text = " / ".join(summary)
        print(f"{index}. {template['name']} - {template.get('description', '')}")
        if summary_text:
            print(f"   {summary_text}")

    while True:
        choice = input(f"请选择{label}编号: ").strip()
        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= len(templates):
                return templates[index - 1]
        print(f"{label}编号无效，请重新输入。")


def merge_template(defaults, template):
    merged = deepcopy(defaults)
    values = deepcopy(template.get("values", {}))
    template_tags = values.pop("tags", None)
    merged.update(values)
    if template_tags:
        merged["tags"] = {**merged.get("tags", {}), **template_tags}
    return merged


def manage_templates():
    while True:
        store = load_template_store()
        print("\n========== 模板管理 ==========")
        print("\n操作：")
        print("1. 管理规格模板")
        print("2. 管理环境模板")
        print("0. 返回主菜单")
        choice = input("输入编号: ").strip()
        if choice == "1":
            manage_template_group(store, "spec_templates", "规格模板")
        elif choice == "2":
            manage_template_group(store, "environment_templates", "环境模板")
        elif choice == "0":
            return
        else:
            print("无效输入，请重新选择。")


def manage_template_group(store, key, label):
    while True:
        templates = store[key]
        print(f"\n========== {label}管理 ==========")
        if templates:
            print_templates(templates, label)
        else:
            print(f"当前没有{label}。")
        print("\n操作：")
        print(f"1. 新建{label}")
        print(f"2. 复制{label}")
        print(f"3. 删除{label}")
        print("0. 返回上一级")
        choice = input("输入编号: ").strip()
        if choice == "1":
            create_template(store, key, label)
        elif choice == "2":
            copy_template(store, key, label)
        elif choice == "3":
            delete_template(store, key, label)
        elif choice == "0":
            return
        else:
            print("无效输入，请重新选择。")


def print_templates(templates, label):
    print(f"可用{label}：")
    for index, template in enumerate(templates, start=1):
        values = template.get("values", {})
        stop_mode = values.get("stopped_mode")
        stop_label = stop_mode_to_label(stop_mode) if stop_mode else "-"
        if label == "环境模板":
            print(
                f"{index}. {template['name']} | "
                f"{template.get('description', '')} | "
                f"{values.get('region', '-')} | "
                f"{values.get('availability_zone', '-')} | "
                f"{values.get('vswitch_id', '-')}"
            )
        else:
            print(
                f"{index}. {template['name']} | "
                f"{template.get('description', '')} | "
                f"{values.get('instance_type', '-')} | "
                f"{values.get('system_disk_size', '-')}GiB | "
                f"{values.get('internet_max_bandwidth_out', '-')}Mbps | "
                f"{stop_label}"
            )


def create_template(store, key, label):
    templates = store[key]
    print(f"\n========== 新建{label} ==========")
    name = prompt_new_template_name(templates, label)
    description = prompt_optional_text("模板描述", None) or ""
    values = collect_template_values(key, None)
    templates.append({"name": name, "description": description, "values": values})
    save_template_store(store)
    print(f"{label}已创建: {name}")


def copy_template(store, key, label):
    templates = store[key]
    if not templates:
        print(f"当前没有可复制的{label}。")
        return
    source = choose_template(templates, label)
    print(f"复制{label}: {source['name']}")
    name = prompt_new_template_name(templates, label)
    description = prompt_optional_text("模板描述", source.get("description", ""))
    values = collect_template_values(key, source.get("values", {}))
    templates.append(
        {
            "name": name,
            "description": description or "",
            "values": values,
        }
    )
    save_template_store(store)
    print(f"{label}已复制为: {name}")


def delete_template(store, key, label):
    templates = store[key]
    if not templates:
        print(f"当前没有可删除的{label}。")
        return
    template = choose_template(templates, label)
    if not prompt_bool(f"确认删除{label} {template['name']}", False):
        print("已取消删除。")
        return
    store[key] = [item for item in templates if item["name"] != template["name"]]
    save_template_store(store)
    print(f"{label}已删除: {template['name']}")


def prompt_new_template_name(templates, label):
    existing = {item["name"] for item in templates}
    while True:
        name = prompt_text(f"{label}名称")
        if name in existing:
            print(f"{label}名称已存在，请更换。")
            continue
        return name


def collect_template_values(key, initial):
    base = deepcopy(initial or {})
    if key == "environment_templates":
        values = {}
        values["region"] = prompt_text("region", base.get("region", "cn-hangzhou"))
        values["availability_zone"] = prompt_text("availability_zone", base.get("availability_zone", "cn-hangzhou-h"))
        values["image_id"] = prompt_text("image_id", base.get("image_id", "centos_7_9_x64_20G_alibase_20240628.vhd"))
        values["vpc_id"] = prompt_optional_text("vpc_id", base.get("vpc_id"))
        values["vswitch_id"] = prompt_text("vswitch_id", base.get("vswitch_id", "vsw-xxxxxxxxxxxxxxxxx"))
        values["security_group_ids"] = prompt_list(
            "security_group_ids",
            base.get("security_group_ids", ["sg-xxxxxxxxxxxxxxxxx"]),
        )
        values["login_username"] = prompt_text("login_username", base.get("login_username", "root"))
        values["password"] = prompt_secret("password", base.get("password"))
        values["key_name"] = prompt_optional_text("key_name（可选；留空默认使用 username + password）", base.get("key_name"))
        values["tags"] = prompt_tags("tags", base.get("tags", {}))
        return values

    values = {}
    values["instance_type"] = prompt_text("instance_type", base.get("instance_type", "ecs.g7.large"))
    values["system_disk_category"] = prompt_text(
        "system_disk_category",
        base.get("system_disk_category", "cloud_essd"),
    )
    values["system_disk_size"] = prompt_int(
        "system_disk_size",
        int(base.get("system_disk_size", 40)),
    )
    values["internet_max_bandwidth_out"] = prompt_int(
        "internet_max_bandwidth_out",
        int(base.get("internet_max_bandwidth_out", 5)),
    )
    values["desired_status"] = prompt_choice(
        "desired_status",
        ["Running", "Stopped"],
        base.get("desired_status", "Running"),
    )
    values["install_docker_engine"] = prompt_bool(
        "install_docker_engine（自动安装 Docker Engine）",
        base.get("install_docker_engine", True),
    )
    if base.get("desired_status", "Running") == "Stopped":
        values["stopped_mode"] = prompt_stop_mode(base.get("stopped_mode", "KeepCharging"))
    else:
        values["stopped_mode"] = "KeepCharging"
    values["tags"] = prompt_tags("tags", base.get("tags", {}))
    return values


def review_template_create_config(config, create_context):
    config["manage_existing_instance"] = False
    config["deletion_protection"] = False
    config["force_delete"] = False
    normalize_create_config(config)

    while True:
        items = build_template_create_items(config)
        print_template_create_defaults(config, create_context, items)
        choice = input("输入 c 直接创建，0 取消，或输入编号调整对应选项: ").strip().lower()
        if not choice:
            choice = "c"
        if choice in {"c", "create"}:
            return config
        if choice == "0":
            return None
        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= len(items):
                edit_template_create_item(config, items[index - 1]["key"])
                normalize_create_config(config)
                continue
        print("无效输入，请重新选择。")


def build_template_create_items(config):
    items = [
        {"key": "region", "label": "region"},
        {"key": "availability_zone", "label": "availability_zone"},
        {"key": "instance_name", "label": "instance_name"},
        {"key": "host_name", "label": "host_name"},
        {"key": "image_id", "label": "image_id"},
        {"key": "instance_type", "label": "instance_type"},
        {"key": "vpc_id", "label": "vpc_id"},
        {"key": "vswitch_id", "label": "vswitch_id"},
        {"key": "security_group_ids", "label": "security_group_ids"},
        {"key": "private_ip", "label": "private_ip"},
        {"key": "internet_charge_type", "label": "internet_charge_type"},
        {"key": "internet_max_bandwidth_out", "label": "internet_max_bandwidth_out"},
        {"key": "instance_charge_type", "label": "instance_charge_type"},
    ]
    if config.get("instance_charge_type") == "PrePaid":
        items.extend(
            [
                {"key": "period_unit", "label": "period_unit"},
                {"key": "period", "label": "period"},
            ]
        )
    items.extend(
        [
            {"key": "system_disk_category", "label": "system_disk_category"},
            {"key": "system_disk_size", "label": "system_disk_size"},
            {"key": "system_disk_performance_level", "label": "system_disk_performance_level"},
            {"key": "login_username", "label": "login_username"},
            {"key": "key_name", "label": "key_name"},
            {"key": "password", "label": "password"},
            {"key": "install_docker_engine", "label": "install_docker_engine"},
            {"key": "desired_status", "label": "desired_status"},
        ]
    )
    if should_prompt_stopped_mode_for_create(config):
        items.append({"key": "stopped_mode", "label": "stopped_mode"})
    items.append({"key": "tags", "label": "tags"})
    return items


def print_template_create_defaults(config, create_context, items):
    print("\n========== 模板默认配置 ==========")
    print(f"创建方式: 模板创建")
    if create_context.get("spec_template_name"):
        print(f"规格模板: {create_context['spec_template_name']}")
    if create_context.get("environment_template_name"):
        print(f"环境模板: {create_context['environment_template_name']}")
    for index, item in enumerate(items, start=1):
        print(f"{index}. {item['label']}: {format_create_value(config, item['key'])}")
    print("说明: 创建阶段不展示 force_delete；stopped_mode 仅在新实例按量且初始为 Stopped 时才有意义。")


def format_create_value(config, key):
    value = config.get(key)
    if key == "security_group_ids":
        return ", ".join(value or []) or "-"
    if key == "tags":
        return format_tags(value)
    if key == "password":
        return "[已设置]" if value else "-"
    if key == "install_docker_engine":
        return "是" if value else "否"
    if key == "stopped_mode":
        return stop_mode_to_label(value)
    if value in (None, ""):
        return "-"
    return str(value)


def edit_template_create_item(config, key):
    if key == "region":
        config["region"] = prompt_text("region", config["region"])
    elif key == "availability_zone":
        config["availability_zone"] = prompt_text("availability_zone", config["availability_zone"])
    elif key == "instance_name":
        config["instance_name"] = prompt_text("instance_name", config["instance_name"])
    elif key == "host_name":
        config["host_name"] = prompt_text("host_name", config["host_name"])
    elif key == "image_id":
        config["image_id"] = prompt_text("image_id", config["image_id"])
    elif key == "instance_type":
        config["instance_type"] = prompt_text("instance_type", config["instance_type"])
    elif key == "vpc_id":
        config["vpc_id"] = prompt_optional_text("vpc_id（可选，通常设置 vswitch_id 即可）", config["vpc_id"])
    elif key == "vswitch_id":
        config["vswitch_id"] = prompt_text("vswitch_id", config["vswitch_id"])
    elif key == "security_group_ids":
        config["security_group_ids"] = prompt_list("security_group_ids", config["security_group_ids"])
    elif key == "private_ip":
        config["private_ip"] = prompt_optional_text("private_ip", config["private_ip"])
    elif key == "internet_charge_type":
        config["internet_charge_type"] = prompt_choice(
            "internet_charge_type",
            ["PayByTraffic", "PayByBandwidth"],
            config["internet_charge_type"],
        )
    elif key == "internet_max_bandwidth_out":
        config["internet_max_bandwidth_out"] = prompt_int(
            "internet_max_bandwidth_out",
            config["internet_max_bandwidth_out"],
        )
    elif key == "instance_charge_type":
        config["instance_charge_type"] = prompt_choice(
            "instance_charge_type",
            ["PostPaid", "PrePaid"],
            config["instance_charge_type"],
        )
    elif key == "period_unit":
        config["period_unit"] = prompt_choice("period_unit", ["Month", "Week"], config["period_unit"])
    elif key == "period":
        config["period"] = prompt_int("period", config["period"] or 1)
    elif key == "system_disk_category":
        config["system_disk_category"] = prompt_text("system_disk_category", config["system_disk_category"])
    elif key == "system_disk_size":
        config["system_disk_size"] = prompt_int("system_disk_size", config["system_disk_size"])
    elif key == "system_disk_performance_level":
        config["system_disk_performance_level"] = prompt_optional_text(
            "system_disk_performance_level",
            config["system_disk_performance_level"],
        )
    elif key == "login_username":
        config["login_username"] = prompt_text("login_username", config["login_username"])
    elif key == "key_name":
        value = prompt_optional_text("key_name（可选；留空默认使用 username + password 登录，输入 - 表示清空）", config["key_name"])
        config["key_name"] = None if value == "-" else value
    elif key == "password":
        config["password"] = prompt_secret("password", config.get("password"))
    elif key == "install_docker_engine":
        config["install_docker_engine"] = prompt_bool(
            "install_docker_engine（自动安装 Docker Engine）",
            config["install_docker_engine"],
        )
    elif key == "desired_status":
        config["desired_status"] = prompt_choice("desired_status", ["Running", "Stopped"], config["desired_status"])
    elif key == "stopped_mode":
        config["stopped_mode"] = prompt_stop_mode(config.get("stopped_mode", "KeepCharging"))
    elif key == "tags":
        config["tags"] = prompt_tags("tags", config["tags"])


def normalize_create_config(config):
    if config["instance_charge_type"] == "PrePaid":
        config["period_unit"] = config.get("period_unit") or "Month"
        config["period"] = config.get("period") or 1
        config["stopped_mode"] = "Not-applicable"
    else:
        config["period"] = None
        config["period_unit"] = "Month"
        if not should_prompt_stopped_mode_for_create(config):
            config["stopped_mode"] = "KeepCharging"
        elif config.get("stopped_mode") == "Not-applicable":
            config["stopped_mode"] = "KeepCharging"

    if config.get("key_name"):
        config["password"] = None
    elif not config.get("password"):
        config["password"] = "ChangeMe_123456!"

    config["deletion_protection"] = False
    config["force_delete"] = False


def should_prompt_stopped_mode_for_create(config):
    return config.get("instance_charge_type") == "PostPaid" and config.get("desired_status") == "Stopped"


def confirm_create_summary(config, create_context):
    print("\n========== 创建摘要 ==========")
    mode = "模板创建" if create_context.get("mode") == "template" else "自定义创建"
    print(f"创建方式: {mode}")
    if create_context.get("spec_template_name"):
        print(f"规格模板: {create_context['spec_template_name']}")
        if create_context.get("spec_template_description"):
            print(f"规格模板说明: {create_context['spec_template_description']}")
    if create_context.get("environment_template_name"):
        print(f"环境模板: {create_context['environment_template_name']}")
        if create_context.get("environment_template_description"):
            print(f"环境模板说明: {create_context['environment_template_description']}")
    print(f"地域: {config.get('region')}")
    print(f"可用区: {config.get('availability_zone')}")
    print(f"实例名称: {config.get('instance_name')}")
    print(f"规格: {config.get('instance_type')}")
    print(f"镜像: {config.get('image_id')}")
    print(f"系统盘: {config.get('system_disk_category')} / {config.get('system_disk_size')}GiB")
    print(f"公网带宽: {config.get('internet_max_bandwidth_out')}Mbps")
    print(f"VPC: {config.get('vpc_id') or '-'}")
    print(f"交换机: {config.get('vswitch_id')}")
    print(f"安全组: {', '.join(config.get('security_group_ids', []))}")
    print(f"登录用户: {config.get('login_username') or '-'}")
    print(f"登录方式: {'密钥对' if config.get('key_name') else '用户名 + 密码'}")
    print(f"自动安装 Docker Engine: {'是' if config.get('install_docker_engine') else '否'}")
    print(f"启动状态: {config.get('desired_status')}")
    print(f"停机模式: {stop_mode_to_label(config.get('stopped_mode'))}")
    print(f"标签: {format_tags(config.get('tags', {}))}")
    return prompt_bool("确认按以上配置创建 ECS", True)


def import_existing_instance(instance):
    print(f"\n开始纳管实例 {instance.get('id')} ({instance.get('name') or '未命名'}) ...")
    config = build_import_seed(instance)
    write_interactive_var_file(config)

    managed_id = get_managed_instance_id()
    if managed_id and managed_id != instance.get("id"):
        print(f"当前 state 正在跟踪 {managed_id}，将先从 state 中移除再导入新实例。")
        run_terraform(["state", "rm", RESOURCE_ADDRESS], cwd=ROOT)

    if not managed_id or managed_id != instance.get("id"):
        run_terraform(
            ["import", "-input=false", f"-var-file={INTERACTIVE_VARS_FILE.name}", RESOURCE_ADDRESS, instance["id"]],
            cwd=ROOT,
        )

    state_values = read_managed_resource_values()
    config = build_config_from_state(state_values, instance["region"])
    write_interactive_var_file(config)
    return config


def build_import_seed(instance):
    key_name = instance.get("key_name") or None
    return {
        "region": instance["region"],
        "availability_zone": instance.get("availability_zone"),
        "instance_name": instance.get("name") or instance.get("id"),
        "host_name": instance.get("name") or instance.get("id"),
        "image_id": instance.get("image_id"),
        "instance_type": instance.get("instance_type"),
        "system_disk_category": "cloud_essd",
        "system_disk_size": 40,
        "system_disk_performance_level": None,
        "vpc_id": instance.get("vpc_id"),
        "vswitch_id": instance.get("vswitch_id"),
        "security_group_ids": instance.get("security_groups") or [],
        "private_ip": instance.get("private_ip"),
        "internet_max_bandwidth_out": int(instance.get("internet_max_bandwidth_out") or 0),
        "internet_charge_type": instance.get("internet_charge_type") or "PayByTraffic",
        "instance_charge_type": instance.get("instance_charge_type") or "PostPaid",
        "period": None,
        "period_unit": "Month",
        "key_name": key_name,
        "login_username": "root",
        "password": None,
        "user_data": None,
        "install_docker_engine": False,
        "desired_status": instance.get("status") or "Running",
        "stopped_mode": "KeepCharging",
        "operator_type": "upgrade",
        "deletion_protection": False,
        "force_delete": False,
        "tags": instance.get("tags") or {},
        "manage_existing_instance": True,
    }


def build_config_from_state(values, region):
    if not values:
        raise RuntimeError("未能从 terraform state 中读取已导入实例的信息。")

    return {
        "region": region,
        "availability_zone": values.get("availability_zone"),
        "instance_name": values.get("instance_name"),
        "host_name": values.get("host_name"),
        "image_id": values.get("image_id"),
        "instance_type": values.get("instance_type"),
        "system_disk_category": values.get("system_disk_category") or "cloud_essd",
        "system_disk_size": int(values.get("system_disk_size") or 40),
        "system_disk_performance_level": values.get("system_disk_performance_level"),
        "vpc_id": values.get("vpc_id"),
        "vswitch_id": values.get("vswitch_id"),
        "security_group_ids": values.get("security_groups") or [],
        "private_ip": values.get("private_ip"),
        "internet_max_bandwidth_out": int(values.get("internet_max_bandwidth_out") or 0),
        "internet_charge_type": values.get("internet_charge_type") or "PayByTraffic",
        "instance_charge_type": values.get("instance_charge_type") or "PostPaid",
        "period": values.get("period"),
        "period_unit": values.get("period_unit") or "Month",
        "key_name": values.get("key_name"),
        "login_username": "root",
        "password": None,
        "user_data": None,
        "install_docker_engine": False,
        "desired_status": values.get("status") or "Running",
        "stopped_mode": values.get("stopped_mode") or "KeepCharging",
        "operator_type": "upgrade",
        "deletion_protection": bool(values.get("deletion_protection") or False),
        "force_delete": False,
        "tags": values.get("tags") or {},
        "manage_existing_instance": True,
    }


def collect_update_inputs(config):
    print("\n========== 更新 ECS ==========")
    updated = deepcopy(config)
    updated["instance_name"] = prompt_text("instance_name", updated["instance_name"])
    updated["host_name"] = prompt_optional_text("host_name", updated["host_name"])
    updated["image_id"] = prompt_text("image_id", updated["image_id"])
    current_type = updated["instance_type"]
    updated["instance_type"] = prompt_text("instance_type", updated["instance_type"])
    if updated["instance_type"] != current_type:
        updated["operator_type"] = prompt_choice("operator_type", ["upgrade", "downgrade"], updated["operator_type"])
    updated["vpc_id"] = prompt_optional_text("vpc_id（可选，通常设置 vswitch_id 即可）", updated["vpc_id"])
    updated["vswitch_id"] = prompt_text("vswitch_id", updated["vswitch_id"])
    updated["security_group_ids"] = prompt_list("security_group_ids", updated["security_group_ids"])
    updated["private_ip"] = prompt_optional_text("private_ip", updated["private_ip"])
    updated["internet_charge_type"] = prompt_choice(
        "internet_charge_type",
        ["PayByTraffic", "PayByBandwidth"],
        updated["internet_charge_type"],
    )
    updated["internet_max_bandwidth_out"] = prompt_int(
        "internet_max_bandwidth_out",
        updated["internet_max_bandwidth_out"],
    )
    updated["system_disk_category"] = prompt_text("system_disk_category", updated["system_disk_category"])
    updated["system_disk_size"] = prompt_int("system_disk_size", updated["system_disk_size"])
    updated["system_disk_performance_level"] = prompt_optional_text(
        "system_disk_performance_level",
        updated["system_disk_performance_level"],
    )
    key_name_input = prompt_optional_text(
        "key_name（输入 - 表示清空，直接回车表示保持当前）",
        updated["key_name"],
        empty_means_default=True,
    )
    if key_name_input == "-":
        updated["key_name"] = None
    elif key_name_input != "__KEEP__":
        updated["key_name"] = key_name_input

    updated["login_username"] = prompt_text("login_username", updated.get("login_username", "root"))
    password = prompt_optional_text("password（留空表示不修改）", None)
    if password:
        updated["password"] = password
        if updated["key_name"]:
            keep_key = prompt_bool("当前仍保留 key_name，password 会被忽略。是否清空 key_name 并改用 password", True)
            if keep_key:
                updated["key_name"] = None
    else:
        updated["password"] = None

    updated["install_docker_engine"] = prompt_bool(
        "install_docker_engine（自动安装 Docker Engine）",
        updated.get("install_docker_engine", True),
    )
    updated["desired_status"] = prompt_choice("desired_status", ["Running", "Stopped"], updated["desired_status"])
    if updated["instance_charge_type"] == "PostPaid":
        updated["stopped_mode"] = prompt_stop_mode(updated["stopped_mode"])
    else:
        updated["stopped_mode"] = "Not-applicable"
    updated["deletion_protection"] = prompt_bool("deletion_protection", updated["deletion_protection"])
    updated["force_delete"] = prompt_bool("force_delete", updated["force_delete"])
    updated["tags"] = prompt_tags("tags", updated["tags"])
    return updated


def prepare_state_for_new_instance():
    managed_id = get_managed_instance_id()
    if not managed_id:
        return True

    print(f"检测到本地 state 正在跟踪实例 {managed_id}。")
    print("新建 ECS 流程不会复用已存在 ECS 的 state，现将自动从本地 state 中移除该绑定，不会删除云上实例。")
    run_terraform(["state", "rm", RESOURCE_ADDRESS], cwd=ROOT)
    return True


def execute_apply(config):
    write_interactive_var_file(config)
    print("\n========== Terraform Plan ==========")
    run_terraform(["plan", "-input=false", f"-var-file={INTERACTIVE_VARS_FILE.name}"], cwd=ROOT)
    if not prompt_bool("是否执行 apply", True):
        print("已取消 apply。")
        return False
    print("\n========== Terraform Apply ==========")
    run_terraform(["apply", "-auto-approve", "-input=false", f"-var-file={INTERACTIVE_VARS_FILE.name}"], cwd=ROOT)
    return True


def verify_docker_engine(config):
    print("\n========== Docker Engine 验证 ==========")
    username = config.get("login_username") or "root"
    password = config.get("password")
    host = get_terraform_output_value("public_ip")

    if isinstance(host, list):
        host = next((item for item in host if item), None)

    if not host:
        print("未检测到公网 IP。")
        host = prompt_optional_text("请输入可 SSH 访问地址（例如堡垒机转发地址；留空跳过验证）", None)

    if not host:
        print("已跳过 Docker 验证。")
        return

    if not password:
        print("当前配置没有可用于密码登录的 password，无法自动验证。")
        print(f"可手动执行: ssh {username}@{host} 'docker --version'")
        return

    expect_path = shutil.which("expect")
    if not expect_path:
        print("本机没有 expect，无法自动输入 SSH 密码。")
        print(f"可手动执行: ssh {username}@{host} 'docker --version'")
        return

    print(f"将通过 SSH 登录 {username}@{host}。")
    print("验证流程：SSH 连通性 -> cloud-init -> docker --version -> docker.service。")

    print("\n[1/4] 检查 SSH 登录")
    ssh_result = run_expect_ssh_command(
        expect_path=expect_path,
        host=host,
        username=username,
        password=password,
        remote_command="echo '[ssh-ok]' && id -un && uname -a",
        timeout_seconds=60,
    )
    if ssh_result.returncode != 0:
        explain_ssh_failure(ssh_result, username, host)
        return

    print("\n[2/4] 等待 cloud-init 完成")
    cloud_init_result = run_expect_ssh_command(
        expect_path=expect_path,
        host=host,
        username=username,
        password=password,
        remote_command=(
            "LOG_FILE=/var/log/ecs-docker-install.log; "
            "STATUS_FILE=/var/log/ecs-docker-install.status; "
            "if ! command -v cloud-init >/dev/null 2>&1; then "
            "echo 'cloud-init not installed'; "
            "if [ -f \"$LOG_FILE\" ]; then tail -n 40 \"$LOG_FILE\" || true; fi; "
            "exit 0; "
            "fi; "
            "for i in $(seq 1 90); do "
            "echo \"[poll ${i}/90] cloud-init + docker install status\"; "
            "cloud-init status || true; "
            "if [ -f \"$STATUS_FILE\" ]; then echo '[docker-install-status]'; cat \"$STATUS_FILE\"; else echo '[docker-install-status] not-started'; fi; "
            "if [ -f \"$LOG_FILE\" ]; then echo '[docker-install-log-tail]'; tail -n 20 \"$LOG_FILE\" || true; else echo '[docker-install-log-tail] log file not created yet'; fi; "
            "if cloud-init status 2>/dev/null | grep -q 'status: done'; then exit 0; fi; "
            "if cloud-init status 2>/dev/null | grep -q 'status: error'; then exit 1; fi; "
            "sleep 10; "
            "done; "
            "echo 'Timed out waiting for cloud-init.' >&2; "
            "exit 3"
        ),
        timeout_seconds=900,
    )
    if cloud_init_result.returncode != 0:
        explain_timeout_or_generic_failure(cloud_init_result, "等待 cloud-init 完成")
        return

    print("\n[3/4] 检查 Docker CLI")
    docker_version_result = run_expect_ssh_command(
        expect_path=expect_path,
        host=host,
        username=username,
        password=password,
        remote_command="docker --version",
        timeout_seconds=90,
    )
    if docker_version_result.returncode != 0:
        print("Docker CLI 检查失败，开始收集诊断信息。")
        diagnostics_result = run_expect_ssh_command(
            expect_path=expect_path,
            host=host,
            username=username,
            password=password,
            remote_command=(
                "set -x; "
                "command -v docker || true; "
                "if command -v systemctl >/dev/null 2>&1; then "
                "systemctl is-active docker || true; "
                "systemctl status docker --no-pager -l || true; "
                "fi; "
                "if command -v cloud-init >/dev/null 2>&1; then "
                "cloud-init status || true; "
                "fi; "
                "test -f /var/log/ecs-docker-install.status && cat /var/log/ecs-docker-install.status || true; "
                "test -f /var/log/ecs-docker-install.log && tail -n 80 /var/log/ecs-docker-install.log || true; "
                "test -f /var/log/cloud-init-output.log && tail -n 80 /var/log/cloud-init-output.log || true"
            ),
            timeout_seconds=180,
        )
        explain_timeout_or_generic_failure(docker_version_result, "检查 docker --version")
        if diagnostics_result.returncode != 0:
            print("诊断信息收集未完整完成，请手动登录 ECS 继续检查。")
        return

    print("\n[4/4] 检查 Docker 服务状态")
    docker_service_result = run_expect_ssh_command(
        expect_path=expect_path,
        host=host,
        username=username,
        password=password,
        remote_command=(
            "if command -v systemctl >/dev/null 2>&1; then "
            "systemctl is-active docker && systemctl status docker --no-pager --lines=20; "
            "else echo 'systemctl not available'; fi"
        ),
        timeout_seconds=90,
    )
    if docker_service_result.returncode != 0:
        explain_timeout_or_generic_failure(docker_service_result, "检查 docker.service")
        return

    print("Docker Engine 验证通过。")


def run_expect_ssh_command(expect_path, host, username, password, remote_command, timeout_seconds):
    script = r'''
set timeout $env(SSH_TIMEOUT)
set host $env(SSH_HOST)
set username $env(SSH_USERNAME)
set password $env(SSH_PASSWORD)
set remote_command $env(SSH_REMOTE_COMMAND)
set password_sent 0
spawn ssh -tt -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 "$username@$host" "$remote_command"
expect {
    -re "(?i)are you sure you want to continue connecting" {
        send -- "yes\r"
        exp_continue
    }
    -re "(?i)(?:password|passphrase).*:" {
        if {$password_sent >= 3} {
            puts stderr "SSH password authentication failed after multiple attempts."
            exit 2
        }
        incr password_sent
        send -- "$password\r"
        exp_continue
    }
    -re "(?i)permission denied" {
        puts stderr "SSH password authentication failed: Permission denied."
        exit 2
    }
    timeout {
        puts stderr "SSH command timed out."
        exit 3
    }
    eof
}
catch wait result
exit [lindex $result 3]
'''
    env = os.environ.copy()
    env.update(
        {
            "SSH_HOST": str(host),
            "SSH_USERNAME": username,
            "SSH_PASSWORD": password,
            "SSH_REMOTE_COMMAND": remote_command,
            "SSH_TIMEOUT": str(timeout_seconds),
        }
    )
    return subprocess.run([expect_path, "-c", script], text=True, env=env)


def explain_ssh_failure(result, username, host):
    if result.returncode == 2:
        print("SSH 登录失败：用户名或密码不正确，或当前镜像不允许密码登录。")
    elif result.returncode == 3:
        print("SSH 登录失败：连接超时。请检查公网 IP、22 端口、安全组和实例启动状态。")
    else:
        print("SSH 登录失败。请检查网络连通性和实例登录配置。")
    print(f"可手动执行: ssh {username}@{host}")


def explain_timeout_or_generic_failure(result, stage):
    if result.returncode == 3:
        print(f"{stage} 超时。实例可能仍在执行 cloud-init 或安装脚本。")
    else:
        print(f"{stage} 失败。请根据上面的远端输出检查具体原因。")


def get_terraform_output_value(name):
    raw = run_terraform(["output", "-json", name], cwd=ROOT, capture_output=True)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw.strip()


def execute_reboot(config):
    if not prompt_bool("将执行先停止再启动的重启流程，是否继续", True):
        print("已取消重启。")
        return
    stopped = deepcopy(config)
    stopped["desired_status"] = "Stopped"
    write_interactive_var_file(stopped)
    print("\n========== 停止实例 ==========")
    run_terraform(["apply", "-auto-approve", "-input=false", f"-var-file={INTERACTIVE_VARS_FILE.name}"], cwd=ROOT)

    started = deepcopy(config)
    started["desired_status"] = "Running"
    write_interactive_var_file(started)
    print("\n========== 启动实例 ==========")
    run_terraform(["apply", "-auto-approve", "-input=false", f"-var-file={INTERACTIVE_VARS_FILE.name}"], cwd=ROOT)


def execute_destroy(config, instance):
    write_interactive_var_file(config)
    print("\n========== Terraform Destroy Plan ==========")
    run_terraform(["plan", "-destroy", "-input=false", f"-var-file={INTERACTIVE_VARS_FILE.name}"], cwd=ROOT)
    confirmed = prompt_bool(
        f"确认释放实例 {instance.get('id')} ({instance.get('name') or '未命名'})",
        False,
    )
    if not confirmed:
        print("已取消释放。")
        return
    print("\n========== Terraform Destroy ==========")
    run_terraform(["destroy", "-auto-approve", "-input=false", f"-var-file={INTERACTIVE_VARS_FILE.name}"], cwd=ROOT)


def write_interactive_var_file(config):
    INTERACTIVE_VARS_FILE.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def get_managed_instance_id():
    values = read_managed_resource_values()
    if not values:
        return None
    return values.get("id")


def read_managed_resource_values():
    state_path = ROOT / "terraform.tfstate"
    if not state_path.exists():
        return None

    raw = run_terraform(["show", "-json"], cwd=ROOT, capture_output=True)
    if not raw:
        return None
    data = json.loads(raw)
    root_module = data.get("values", {}).get("root_module")
    if not root_module:
        return None

    for resource in iterate_resources(root_module):
        if resource.get("address") == RESOURCE_ADDRESS:
            return resource.get("values")
    return None


def iterate_resources(module):
    for resource in module.get("resources", []):
        yield resource
    for child in module.get("child_modules", []):
        yield from iterate_resources(child)


def show_terraform_error_help(exc, context=None):
    combined = "\n".join(part for part in [exc.stdout, exc.stderr] if part).strip()
    if "InvalidAccountStatus.NotEnoughBalance" in combined:
        print("\n========== 失败原因 ==========")
        print("阿里云拒绝了本次 ECS 创建/变更，因为账号余额不足，或账号存在欠费状态。")
        print("当前项目默认的新建实例计费方式是 PostPaid（按量付费），这类下单也要求账号可正常支付。")
        print("\n建议处理：")
        print("1. 到阿里云费用中心充值余额，并先结清欠费账单。")
        print("2. 充值后重新执行创建。")
        print("3. 如果你本来希望用包年包月，请把 instance_charge_type 改成 PrePaid，并设置 period / period_unit。")
        print("4. 即使改成 PrePaid，也仍然需要账户能成功完成支付；它不是绕过余额问题的手段。")
        print("\n在当前控制台里：")
        print("1. 重新进入“新建 ECS”。")
        print("2. 模板创建时，在默认配置页修改 instance_charge_type。")
        print("3. 如果选 PrePaid，再补 period_unit 和 period。")
        return

    if context == "query":
        print("\n========== 查询失败 ==========")
        print("Terraform 查询 ECS 失败。请检查地域、凭证和阿里云 API 可用性后重试。")
        return

    print("\n========== Terraform 失败 ==========")
    print("Terraform 执行失败。请根据上面的原始错误信息检查配置后重试。")


def run_terraform(args, cwd, capture_output=False):
    command = ["terraform", *args]
    print(f"\n$ (cd {cwd} && {' '.join(shlex.quote(part) for part in command)})")
    env = os.environ.copy()
    env.update(RUNTIME_CREDENTIALS)
    result = subprocess.run(
        command,
        cwd=cwd,
        text=True,
        capture_output=True,
        env=env,
    )
    if result.stdout:
        print(result.stdout.rstrip())
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr)
    if result.returncode != 0:
        raise TerraformCommandError(
            args=command,
            cwd=cwd,
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
        )
    return result.stdout if capture_output else ""


def truncate(value, length):
    text = str(value or "")
    if len(text) <= length:
        return text
    return text[: max(0, length - 3)] + "..."


def prompt_text(label, default=None, mask_input=False):
    while True:
        prompt = f"{label}"
        if default not in (None, ""):
            prompt += f" [{default}]"
        prompt += ": "
        value = getpass(prompt) if mask_input else input(prompt)
        value = value.strip()
        if value:
            return value
        if default not in (None, ""):
            return default
        print(f"{label} 不能为空。")


def prompt_secret(label, default=None):
    while True:
        prompt = f"{label}"
        if default not in (None, ""):
            prompt += " [已设置，直接回车沿用]"
        prompt += ": "
        value = getpass(prompt).strip()
        if value:
            return value
        if default not in (None, ""):
            return default
        print(f"{label} 不能为空。")


def prompt_optional_text(label, default=None, empty_means_default=False):
    prompt = f"{label}"
    if default not in (None, ""):
        prompt += f" [{default}]"
    prompt += ": "
    value = input(prompt).strip()
    if not value:
        if empty_means_default:
            return "__KEEP__"
        return default
    return value


def prompt_int(label, default):
    while True:
        value = prompt_text(label, str(default) if default is not None else None)
        try:
            return int(value)
        except ValueError:
            print(f"{label} 必须是整数。")


def prompt_bool(label, default):
    default_hint = "Y/n" if default else "y/N"
    while True:
        value = input(f"{label} [{default_hint}]: ").strip().lower()
        if not value:
            return default
        if value in {"y", "yes"}:
            return True
        if value in {"n", "no"}:
            return False
        print("请输入 y 或 n。")


def prompt_list(label, default):
    default_text = ",".join(default or [])
    raw = prompt_text(label, default_text)
    return [item.strip() for item in raw.split(",") if item.strip()]


def prompt_choice(label, choices, default):
    choices_text = "/".join(choices)
    while True:
        value = prompt_text(f"{label} ({choices_text})", default)
        if value in choices:
            return value
        print(f"{label} 只能是: {choices_text}")


def prompt_stop_mode(default):
    default_choice = "1" if default != "StopCharging" else "2"
    print("请选择停机模式：")
    print("1. 普通停机模式 (KeepCharging) - 保留计算资源，恢复更直接，通常继续计费。")
    print("2. 节省停机模式 (StopCharging) - 尽量节省停机成本，部分资源可能释放。")
    while True:
        choice = input(f"输入编号 [1/2，默认 {default_choice}]: ").strip() or default_choice
        if choice in STOP_MODE_CHOICES:
            return STOP_MODE_CHOICES[choice][0]
        print("无效输入，请重新选择。")


def stop_mode_to_label(value):
    if value == "KeepCharging":
        return "普通停机模式"
    if value == "StopCharging":
        return "节省停机模式"
    if value == "Not-applicable":
        return "不适用"
    return str(value or "-")


def format_tags(tags):
    if not tags:
        return "-"
    return ", ".join(f"{key}={value}" for key, value in tags.items())


def prompt_tags(label, default):
    default_text = ",".join(f"{key}={value}" for key, value in (default or {}).items())
    raw = prompt_optional_text(f"{label}（格式 key=value,key2=value2）", default_text)
    if not raw:
        return {}
    result = {}
    for pair in raw.split(","):
        pair = pair.strip()
        if not pair:
            continue
        if "=" not in pair:
            print(f"忽略非法标签项: {pair}")
            continue
        key, value = pair.split("=", 1)
        result[key.strip()] = value.strip()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
