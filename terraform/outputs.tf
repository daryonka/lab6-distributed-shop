output "shop_url" { value = "http://${aws_instance.shop.public_ip}:8080" }
output "shop_public_ip" { value = aws_instance.shop.public_ip }
output "warehouse_public_ip" { value = aws_instance.warehouse.public_ip }
output "bank_public_ip" { value = aws_instance.bank.public_ip }
output "s3_bucket" { value = aws_s3_bucket.data.bucket }
output "rds_endpoint" { value = aws_db_instance.db.address }
