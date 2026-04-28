output "instance_id" {
  description = "ECS 实例 ID。"
  value       = alicloud_instance.ecs.id
}

output "instance_name" {
  description = "ECS 实例名。"
  value       = alicloud_instance.ecs.instance_name
}

output "status" {
  description = "ECS 当前状态。"
  value       = alicloud_instance.ecs.status
}

output "public_ip" {
  description = "公网 IP。无公网时为空。"
  value       = alicloud_instance.ecs.public_ip
}

output "private_ip" {
  description = "主私网 IP。"
  value       = alicloud_instance.ecs.primary_ip_address
}

output "instance_type" {
  description = "ECS 当前规格。"
  value       = alicloud_instance.ecs.instance_type
}
