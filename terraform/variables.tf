variable "db_password" {
  type      = string
  sensitive = true
}
variable "repo_url" {
  description = "URL git-репозиторію з цим кодом (публічний, або з токеном)"
  type        = string
}
variable "my_ip_cidr" {
  description = "Ваша IP-адреса для SSH, напр. 203.0.113.7/32"
  type        = string
}
variable "key_name" {
  description = "Ім'я key pair (у Learner Lab — vockey)"
  type        = string
  default     = "vockey"
}
variable "mode" {
  description = "simple (рівень 1) або 2pc (рівень 2)"
  type        = string
  default     = "2pc"
}
variable "bucket_name" {
  description = "Назва S3-бакета, створеного вручну (в Learner Lab Terraform не може створити бакет)"
  type        = string
}