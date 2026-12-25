data "aws_iam_policy_document" "fetch_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "processing_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "facts_reader_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "evidence_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
  }
}

resource "aws_iam_role" "fetch" {
  name               = "${var.name_prefix}-${var.environment}-fetch"
  assume_role_policy = data.aws_iam_policy_document.fetch_assume.json
  tags               = merge(local.common_tags, { purpose = "sec-fetch-runtime" })
}

resource "aws_iam_role" "processing" {
  name               = "${var.name_prefix}-${var.environment}-processing"
  assume_role_policy = data.aws_iam_policy_document.processing_assume.json
  tags               = merge(local.common_tags, { purpose = "sec-processing-runtime" })
}

resource "aws_iam_role" "facts_reader" {
  name               = "${var.name_prefix}-${var.environment}-facts-reader"
  assume_role_policy = data.aws_iam_policy_document.facts_reader_assume.json
  tags               = merge(local.common_tags, { purpose = "sec-facts-reader-runtime" })
}

resource "aws_iam_role" "evidence" {
  name               = "${var.name_prefix}-${var.environment}-evidence"
  assume_role_policy = data.aws_iam_policy_document.evidence_assume.json
  tags               = merge(local.common_tags, { purpose = "read-only-evidence" })
}

resource "aws_iam_role" "reconciliation" {
  name               = "${var.name_prefix}-${var.environment}-reconciliation"
  assume_role_policy = data.aws_iam_policy_document.evidence_assume.json
  tags               = merge(local.common_tags, { purpose = "receipt-reconciliation" })
}

resource "aws_iam_role_policy_attachment" "fetch_basic" {
  role       = aws_iam_role.fetch.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "processing_basic" {
  role       = aws_iam_role.processing.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "facts_reader_basic" {
  role       = aws_iam_role.facts_reader.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "facts_reader" {
  statement {
    sid       = "ReadExactFactsReaderCredential"
    actions   = ["ssm:GetParameter"]
    resources = [var.facts_reader_credential_parameter_arn]
  }

  # Constrain AWS-managed SSM key use to decryption through SSM for this exact parameter.
  statement {
    sid       = "DecryptFactsReaderCredential"
    actions   = ["kms:Decrypt"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${var.aws_region}.${data.aws_partition.current.dns_suffix}"]
    }

    condition {
      test     = "StringEquals"
      variable = "kms:EncryptionContext:PARAMETER_ARN"
      values   = [var.facts_reader_credential_parameter_arn]
    }
  }
}

resource "aws_iam_role_policy" "facts_reader" {
  name   = "sec-facts-reader-least-privilege"
  role   = aws_iam_role.facts_reader.id
  policy = data.aws_iam_policy_document.facts_reader.json
}

data "aws_iam_policy_document" "fetch" {
  statement {
    sid     = "ReadExactSECUserAgent"
    actions = ["ssm:GetParameter"]
    resources = [
      "arn:${local.partition}:ssm:${var.aws_region}:${local.account_id}:parameter/research-engine/sec/user-agent"
    ]
  }

  # The AWS-managed SSM key ARN is not managed by Terraform; constrain decryption to this parameter via SSM.
  statement {
    sid       = "DecryptSecureSECUserAgent"
    actions   = ["kms:Decrypt"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${var.aws_region}.${data.aws_partition.current.dns_suffix}"]
    }

    condition {
      test     = "StringEquals"
      variable = "kms:EncryptionContext:PARAMETER_ARN"
      values = [
        "arn:${local.partition}:ssm:${var.aws_region}:${local.account_id}:parameter/research-engine/sec/user-agent"
      ]
    }
  }

  # Fetch only captures raw bytes and receipts; outcomes and success markers belong to processing.
  statement {
    sid     = "ArchiveConditionalEvidenceWrites"
    actions = ["s3:PutObject", "s3:GetObject", "s3:GetObjectVersion"]
    resources = [
      "${aws_s3_bucket.evidence.arn}/raw/*",
      "${aws_s3_bucket.evidence.arn}/receipts/*"
    ]
  }

  statement {
    sid       = "ListEvidenceBucket"
    actions   = ["s3:ListBucket", "s3:ListBucketVersions"]
    resources = [aws_s3_bucket.evidence.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["receipts/*"]
    }
  }

  # Prefix listings distinguish absent outcomes and success markers without reading object bodies.
  statement {
    sid       = "ListOutcomeAndSuccessEvidence"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.evidence.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["outcomes/*", "item-success/*"]
    }
  }

  statement {
    sid       = "MutableRateStateOnly"
    actions   = ["s3:GetObject", "s3:GetObjectVersion", "s3:PutObject"]
    resources = ["${aws_s3_bucket.state.arn}/rate-state/*"]
  }

  statement {
    sid       = "MutableRunScopeState"
    actions   = ["s3:GetObject", "s3:GetObjectVersion", "s3:PutObject"]
    resources = ["${aws_s3_bucket.state.arn}/run-scope/*"]
  }

  statement {
    sid       = "FetchFailureDestination"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.fetch_dlq.arn]
  }

  # Retries are one-time schedules that delete themselves, so create is the only call needed.
  statement {
    sid     = "DeferredOneTimeSchedulerControl"
    actions = ["scheduler:CreateSchedule"]
    resources = [
      "arn:${local.partition}:scheduler:${var.aws_region}:${local.account_id}:schedule/default/sec-retry-*"
    ]
  }

  statement {
    sid       = "PassSchedulerExecutionRole"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.scheduler_execution.arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "fetch" {
  name   = "sec-fetch-least-privilege"
  role   = aws_iam_role.fetch.id
  policy = data.aws_iam_policy_document.fetch.json
}

data "aws_iam_policy_document" "processing" {
  statement {
    sid       = "ReadImmutableRunOriginBinding"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.state.arn}/run-scope/*"]
  }

  statement {
    sid     = "ReadReceiptAndRawEvidence"
    actions = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [
      "${aws_s3_bucket.evidence.arn}/receipts/*",
      "${aws_s3_bucket.evidence.arn}/raw/*"
    ]
  }

  statement {
    sid     = "WriteProcessingEvidence"
    actions = ["s3:PutObject", "s3:GetObject", "s3:GetObjectVersion"]
    resources = [
      "${aws_s3_bucket.evidence.arn}/outcomes/*",
      "${aws_s3_bucket.evidence.arn}/item-success/*"
    ]
  }

  statement {
    sid       = "CreateScheduledRunSuccessMarker"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.evidence.arn}/scheduled-run-success/*"]
  }

  statement {
    sid       = "ReadScheduledRunSuccessMarker"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.evidence.arn}/scheduled-run-success/*"]
  }

  statement {
    sid       = "ListItemSuccessMarkers"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.evidence.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["item-success/*"]
    }
  }

  statement {
    sid = "ConsumeProcessingQueue"
    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:GetQueueAttributes",
      "sqs:ChangeMessageVisibility"
    ]
    resources = [aws_sqs_queue.processing.arn]
  }

}

resource "aws_iam_role_policy" "processing" {
  name   = "sec-processing-least-privilege"
  role   = aws_iam_role.processing.id
  policy = data.aws_iam_policy_document.processing.json
}

data "aws_iam_policy_document" "evidence" {
  statement {
    sid     = "ReadImmutableRunScopeBindings"
    actions = ["s3:GetObject"]
    resources = [
      "${aws_s3_bucket.state.arn}/run-scope/*"
    ]
  }

  statement {
    sid     = "ReadImmutableEvidenceOnly"
    actions = ["s3:GetObject", "s3:GetObjectVersion", "s3:ListBucket", "s3:ListBucketVersions"]
    resources = [
      aws_s3_bucket.evidence.arn,
      "${aws_s3_bucket.evidence.arn}/receipts/*",
      "${aws_s3_bucket.evidence.arn}/raw/*",
      "${aws_s3_bucket.evidence.arn}/outcomes/*",
      "${aws_s3_bucket.evidence.arn}/item-success/*",
      "${aws_s3_bucket.evidence.arn}/scheduled-run-success/*"
    ]
  }
}

resource "aws_iam_role_policy" "evidence" {
  name   = "read-only-sec-evidence"
  role   = aws_iam_role.evidence.id
  policy = data.aws_iam_policy_document.evidence.json
}

data "aws_iam_policy_document" "reconciliation" {
  statement {
    sid       = "ReadRunScopeBindings"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.state.arn}/run-scope/*"]
  }

  statement {
    sid     = "ReadRunEvidence"
    actions = ["s3:GetObject"]
    resources = [
      "${aws_s3_bucket.evidence.arn}/receipts/*",
      "${aws_s3_bucket.evidence.arn}/outcomes/*",
      "${aws_s3_bucket.evidence.arn}/item-success/*",
    ]
  }

  statement {
    sid       = "ListRunEvidence"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.evidence.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["receipts/*", "outcomes/*", "item-success/*"]
    }
  }

  statement {
    sid       = "RequeueReceiptNotifications"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.processing.arn]
  }

  # PutMetricData does not support resource-level ARNs; constrain writes to this namespace.
  statement {
    sid       = "PublishReconciliationMetric"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["ResearchEngine/SEC"]
    }
  }
}

resource "aws_iam_role_policy" "reconciliation" {
  name   = "sec-receipt-reconciliation"
  role   = aws_iam_role.reconciliation.id
  policy = data.aws_iam_policy_document.reconciliation.json
}

data "aws_iam_policy_document" "normalization_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "normalization" {
  name               = "${var.name_prefix}-${var.environment}-normalization"
  assume_role_policy = data.aws_iam_policy_document.normalization_assume.json
  tags               = merge(local.common_tags, { purpose = "sec-normalization-runtime" })
}

# Operators assume this role to preview and submit replays; it can read archive metadata and
# enqueue references but cannot write evidence or reach the database.
resource "aws_iam_role" "normalization_replay" {
  name               = "${var.name_prefix}-${var.environment}-normalization-replay"
  assume_role_policy = data.aws_iam_policy_document.evidence_assume.json
  tags               = merge(local.common_tags, { purpose = "normalization-replay-operator" })
}

resource "aws_iam_role_policy_attachment" "normalization_basic" {
  role       = aws_iam_role.normalization.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "normalization" {
  # Normalization only reads archived evidence; it never writes, lists or deletes archive objects.
  statement {
    sid     = "ReadOutcomeReceiptAndRawEvidence"
    actions = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [
      "${aws_s3_bucket.evidence.arn}/outcomes/*",
      "${aws_s3_bucket.evidence.arn}/receipts/*",
      "${aws_s3_bucket.evidence.arn}/raw/*"
    ]
  }

  # Without ListBucket, S3 answers GetObject for a missing key with 403, which would be retried
  # to the DLQ instead of recorded as missing evidence. This must stay unconditioned: a
  # GetObject request carries no s3:prefix, so a prefix condition would never match and the
  # grant would silently do nothing. The cost is that the worker can list key names in the
  # evidence bucket (not read other prefixes), which the operator evidence role already can.
  statement {
    sid       = "DistinguishMissingEvidenceFromDeniedAccess"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.evidence.arn]
  }

  statement {
    sid = "ConsumeNormalizationQueue"
    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:GetQueueAttributes",
      "sqs:ChangeMessageVisibility"
    ]
    resources = [aws_sqs_queue.normalization.arn]
  }

  statement {
    sid       = "ReadExactFactsWorkerCredential"
    actions   = ["ssm:GetParameter"]
    resources = [var.facts_worker_credential_parameter_arn]
  }

  # Constrain AWS-managed SSM key use to decryption through SSM for this exact parameter.
  statement {
    sid       = "DecryptFactsWorkerCredential"
    actions   = ["kms:Decrypt"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${var.aws_region}.${data.aws_partition.current.dns_suffix}"]
    }

    condition {
      test     = "StringEquals"
      variable = "kms:EncryptionContext:PARAMETER_ARN"
      values   = [var.facts_worker_credential_parameter_arn]
    }
  }
}

resource "aws_iam_role_policy" "normalization" {
  name   = "sec-normalization-least-privilege"
  role   = aws_iam_role.normalization.id
  policy = data.aws_iam_policy_document.normalization.json
}

data "aws_iam_policy_document" "normalization_replay" {
  statement {
    sid     = "ReadArchivedOutcomes"
    actions = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [
      "${aws_s3_bucket.evidence.arn}/outcomes/*"
    ]
  }

  # --run-id enumerates keys for a nonempty run prefix. Only outcomes need version access.
  statement {
    sid       = "ListReceiptsByRun"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.evidence.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["receipts/?*/"]
    }
  }

  statement {
    sid       = "ListArchivedOutcomeVersions"
    actions   = ["s3:ListBucket", "s3:ListBucketVersions"]
    resources = [aws_s3_bucket.evidence.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["outcomes/*"]
    }
  }

  statement {
    sid       = "EnqueueReplayReferences"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.normalization.arn]
  }
}

resource "aws_iam_role_policy" "normalization_replay" {
  name   = "sec-normalization-replay-operator"
  role   = aws_iam_role.normalization_replay.id
  policy = data.aws_iam_policy_document.normalization_replay.json
}

resource "aws_iam_role" "normalization_verifier" {
  name               = "${var.name_prefix}-${var.environment}-normalization-verifier"
  assume_role_policy = data.aws_iam_policy_document.evidence_assume.json
  tags               = merge(local.common_tags, { purpose = "normalization-read-only-verifier" })
}

data "aws_iam_policy_document" "normalization_verifier" {
  statement {
    actions   = ["sqs:GetQueueAttributes"]
    resources = [aws_sqs_queue.normalization.arn, aws_sqs_queue.normalization_dlq.arn]
  }

  statement {
    actions   = ["lambda:GetEventSourceMapping"]
    resources = [aws_lambda_event_source_mapping.normalization.arn]
  }

  statement {
    actions   = ["lambda:GetFunctionConfiguration"]
    resources = [aws_lambda_function.normalization.arn]
  }

  statement {
    actions = ["cloudwatch:DescribeAlarms"]
    resources = [
      aws_cloudwatch_metric_alarm.normalization_dlq.arn,
      aws_cloudwatch_metric_alarm.normalization_queue_age.arn,
      aws_cloudwatch_metric_alarm.normalization_queue_depth.arn,
      aws_cloudwatch_metric_alarm.normalization_errors.arn,
      aws_cloudwatch_metric_alarm.normalization_throttles.arn,
    ]
  }

  # GetMetricStatistics has no resource-level authorization. Limit reads to this region.
  statement {
    actions   = ["cloudwatch:GetMetricStatistics"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.aws_region]
    }
  }

  statement {
    actions   = ["s3:GetBucketNotification"]
    resources = [aws_s3_bucket.evidence.arn]
  }

  statement {
    actions   = ["logs:FilterLogEvents"]
    resources = ["${aws_cloudwatch_log_group.normalization.arn}:*"]
  }
}

resource "aws_iam_role_policy" "normalization_verifier" {
  name   = "sec-normalization-read-only-verifier"
  role   = aws_iam_role.normalization_verifier.id
  policy = data.aws_iam_policy_document.normalization_verifier.json
}
