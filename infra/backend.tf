# Partial backend configuration; CI/CD passes bucket, key, region, encrypt=true,
# and use_lockfile=true (Terraform >= 1.10 native S3 locking) via -backend-config.
terraform {
  backend "s3" {}
}
