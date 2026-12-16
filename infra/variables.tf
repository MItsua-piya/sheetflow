variable "project" {
  description = "Prefix for every resource name."
  type        = string
  default     = "sheetflow"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.project))
    error_message = "Use 3 to 21 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "region" {
  description = "AWS region to deploy to."
  type        = string
  default     = "ap-south-1"
}

variable "grader" {
  description = "mock for made-up marks at no cost, gemini for real grading."
  type        = string
  default     = "mock"

  validation {
    condition     = contains(["mock", "gemini"], var.grader)
    error_message = "The grader must be mock or gemini."
  }
}

variable "gemini_model" {
  description = "Gemini model used when grader is gemini."
  type        = string
  default     = "gemini-3.8-flash"
}

variable "mock_seconds" {
  description = "Shortest and longest time the mock grader takes per sheet."
  type        = string
  default     = "20,40"
}

variable "max_concurrency" {
  description = "How many sheets are graded at the same time. Keep it within your Gemini rate limit."
  type        = number
  default     = 5

  validation {
    condition     = var.max_concurrency >= 2 && var.max_concurrency <= 1000
    error_message = "AWS accepts values from 2 to 1000."
  }
}

variable "max_attempts" {
  description = "How often a sheet is tried before it goes to the dead-letter queue."
  type        = number
  default     = 5
}

variable "alert_email" {
  description = "Receives failure alarms and the budget warning. Leave empty to turn both off."
  type        = string
  default     = ""
}

variable "monthly_budget_usd" {
  description = "Send a warning when the account's monthly bill is forecast to pass this amount."
  type        = number
  default     = 5
}
