terraform {
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 5.0" }
    random = { source = "hashicorp/random", version = "~> 3.0" }
    null   = { source = "hashicorp/null", version = "~> 3.0" }
  }
}

provider "aws" {
  region = "us-east-1"
}

data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

# ---------------------------------------------------------------- security groups
resource "aws_security_group" "shop" {
  name        = "lab6-shop"
  description = "Shop: 8080 from internet, SSH from my IP"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port   = 8080
    to_port     = 8080
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.my_ip_cidr]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "warehouse" {
  name        = "lab6-warehouse"
  description = "Warehouse: 8081 from Shop only"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port       = 8081
    to_port         = 8081
    protocol        = "tcp"
    security_groups = [aws_security_group.shop.id]
  }
  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.my_ip_cidr]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "bank" {
  name        = "lab6-bank"
  description = "Bank: 8082 from Shop only"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port       = 8082
    to_port         = 8082
    protocol        = "tcp"
    security_groups = [aws_security_group.shop.id]
  }
  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.my_ip_cidr]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "rds" {
  name        = "lab6-rds"
  description = "RDS: 3306 from service security groups only"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port       = 3306
    to_port         = 3306
    protocol        = "tcp"
    security_groups = [aws_security_group.shop.id, aws_security_group.warehouse.id, aws_security_group.bank.id]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ---------------------------------------------------------------- S3 (чеки receipts/ і резервні копії backups/)
# Ресурс aws_s3_bucket у Learner Lab не працює: політика організації забороняє
# s3:GetBucketObjectLockConfiguration, який провайдер викликає після створення.
# Тому бакет створює й видаляє AWS CLI (потрібен встановлений aws і дійсні облікові дані).
resource "random_id" "suffix" {
  byte_length = 4
}

locals {
  bucket_name = "lab6-shop-${random_id.suffix.hex}"
}

resource "null_resource" "bucket" {
  triggers = { name = local.bucket_name }

  provisioner "local-exec" {
    command = "aws s3 mb s3://${self.triggers.name} --region us-east-1"
  }

  # terraform destroy: порожнить і видаляє бакет (інстанси на той момент уже видалені)
  provisioner "local-exec" {
    when    = destroy
    command = "aws s3 rb s3://${self.triggers.name} --force --region us-east-1"
  }
}

# ---------------------------------------------------------------- RDS
resource "aws_db_subnet_group" "db" {
  name       = "lab6-db-subnets"
  subnet_ids = data.aws_subnets.default.ids
}

resource "aws_db_instance" "db" {
  identifier              = "lab6-db"
  engine                  = "mysql"
  engine_version          = "8.0"
  instance_class          = "db.t3.micro"
  allocated_storage       = 20
  username                = "admin"
  password                = var.db_password
  db_subnet_group_name    = aws_db_subnet_group.db.name
  vpc_security_group_ids  = [aws_security_group.rds.id]
  publicly_accessible     = false
  multi_az                = false
  skip_final_snapshot     = true
  backup_retention_period = 0
}

# ---------------------------------------------------------------- EC2
locals {
  base_env = [
    "DB_HOST=${aws_db_instance.db.address}",
    "DB_USER=admin",
    "DB_PASSWORD=${var.db_password}",
    "AWS_DEFAULT_REGION=us-east-1",
  ]
}

resource "aws_instance" "warehouse" {
  ami                    = data.aws_ssm_parameter.al2023.value
  instance_type          = "t3.micro"
  key_name               = var.key_name
  iam_instance_profile   = "LabInstanceProfile"
  vpc_security_group_ids = [aws_security_group.warehouse.id]
  user_data = templatefile("${path.module}/user_data.sh.tpl", {
    service  = "warehouse"
    repo_url = var.repo_url
    env      = join("\n", concat(local.base_env, ["DB_NAME=warehouse", "PORT=8081", "NAIVE=0"]))
  })
  user_data_replace_on_change = true
  tags                        = { Name = "lab6-warehouse" }
}

resource "aws_instance" "bank" {
  ami                    = data.aws_ssm_parameter.al2023.value
  instance_type          = "t3.micro"
  key_name               = var.key_name
  iam_instance_profile   = "LabInstanceProfile"
  vpc_security_group_ids = [aws_security_group.bank.id]
  user_data = templatefile("${path.module}/user_data.sh.tpl", {
    service  = "bank"
    repo_url = var.repo_url
    env      = join("\n", concat(local.base_env, ["DB_NAME=bank", "PORT=8082"]))
  })
  user_data_replace_on_change = true
  tags                        = { Name = "lab6-bank" }
}

resource "aws_instance" "shop" {
  ami                    = data.aws_ssm_parameter.al2023.value
  instance_type          = "t3.micro"
  key_name               = var.key_name
  iam_instance_profile   = "LabInstanceProfile"
  vpc_security_group_ids = [aws_security_group.shop.id]
  user_data = templatefile("${path.module}/user_data.sh.tpl", {
    service  = "shop"
    repo_url = var.repo_url
    env = join("\n", concat(local.base_env, [
      "DB_NAME=shop",
      "PORT=8080",
      "MODE=${var.mode}",
      "S3_BUCKET=${local.bucket_name}",
      "WAREHOUSE_URL=http://${aws_instance.warehouse.private_ip}:8081",
      "BANK_URL=http://${aws_instance.bank.private_ip}:8082",
    ]))
  })
  user_data_replace_on_change = true
  depends_on                  = [null_resource.bucket]
  tags                        = { Name = "lab6-shop" }
}