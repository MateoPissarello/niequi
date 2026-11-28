# One-time bootstrap module to create GitHub Actions OIDC Provider + Deploy IAM Role
# without storing any static AWS Access Keys in GitHub Secrets.
terraform {
  required_version = ">= 1.9.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.80"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

variable "aws_region" {
  type    = string
  default = "us-east-1"
}

variable "github_repo" {
  type        = string
  description = "GitHub repository in owner/repo format (e.g. MateoPissarello/kala-nequi)"
}

resource "aws_iam_openid_connect_provider" "github" {
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1", "1c58a3a8518e8759bf075b76b750d4f2df264fcd"]
}

data "aws_iam_policy_document" "github_assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values = [
        "repo:${var.github_repo}:*",
        "repo:${split("/", var.github_repo)[0]}@*/${split("/", var.github_repo)[1]}@*:*",
      ]
    }
  }
}

resource "aws_iam_role" "github_deploy" {
  name               = "nequi-github-actions-deploy-role"
  assume_role_policy = data.aws_iam_policy_document.github_assume.json
}

# Scoped to AdministratorAccess within this sandbox project so Terraform can manage
# VPC, ECS, DynamoDB, Cognito, WAF, CloudFront, Lambda, CloudTrail, Budgets, and IAM roles.
# In enterprise production, restrict via IAM Permissions Boundary.
resource "aws_iam_role_policy_attachment" "deploy_admin" {
  role       = aws_iam_role.github_deploy.name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}

output "github_actions_role_arn" {
  description = "Set this value as AWS_DEPLOY_ROLE_ARN secret/variable in GitHub Actions"
  value       = aws_iam_role.github_deploy.arn
}
