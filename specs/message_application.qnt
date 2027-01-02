module message_application {
  // One-message abstraction of preview, external authorization, confirmation,
  // atomic rejection, stale-version checks and idempotent retry.
  var version: int
  var previewVersion: int
  var hasPreview: bool
  var validPreview: bool
  var authorized: bool
  var confirmed: bool
  var conflict: bool
  var duplicate: bool
  var applied: bool
  var recordCount: int
  var result: str
  var authorizedCommit: bool
  var confirmedCommit: bool
  var previewCommit: bool
  var conflictCommit: bool
  var commitVersion: int
  var rejectionVersion: int
  var rejectionCount: int
  var duplicateVersion: int
  var duplicateCount: int

  action init = all {
    version' = 0,
    previewVersion' = 0,
    hasPreview' = false,
    validPreview' = false,
    authorized' = false,
    confirmed' = false,
    conflict' = false,
    duplicate' = false,
    applied' = false,
    recordCount' = 0,
    result' = "NONE",
    authorizedCommit' = false,
    confirmedCommit' = false,
    previewCommit' = false,
    conflictCommit' = false,
    commitVersion' = 0,
    rejectionVersion' = 0,
    rejectionCount' = 0,
    duplicateVersion' = 0,
    duplicateCount' = 0
  }

  action previewMessage = all {
    version' = version,
    previewVersion' = version,
    hasPreview' = true,
    validPreview' = true,
    authorized' = false,
    confirmed' = false,
    conflict' = false,
    duplicate' = applied,
    applied' = applied,
    recordCount' = recordCount,
    result' = "NONE",
    authorizedCommit' = authorizedCommit,
    confirmedCommit' = confirmedCommit,
    previewCommit' = previewCommit,
    conflictCommit' = conflictCommit,
    commitVersion' = commitVersion,
    rejectionVersion' = rejectionVersion,
    rejectionCount' = rejectionCount,
    duplicateVersion' = duplicateVersion,
    duplicateCount' = duplicateCount
  }

  action authorize = all {
    hasPreview,
    version' = version,
    previewVersion' = previewVersion,
    hasPreview' = hasPreview,
    validPreview' = validPreview,
    authorized' = true,
    confirmed' = confirmed,
    conflict' = conflict,
    duplicate' = duplicate,
    applied' = applied,
    recordCount' = recordCount,
    result' = "NONE",
    authorizedCommit' = authorizedCommit,
    confirmedCommit' = confirmedCommit,
    previewCommit' = previewCommit,
    conflictCommit' = conflictCommit,
    commitVersion' = commitVersion,
    rejectionVersion' = rejectionVersion,
    rejectionCount' = rejectionCount,
    duplicateVersion' = duplicateVersion,
    duplicateCount' = duplicateCount
  }

  action confirmFact = all {
    hasPreview,
    version' = version,
    previewVersion' = previewVersion,
    hasPreview' = hasPreview,
    validPreview' = validPreview,
    authorized' = authorized,
    confirmed' = true,
    conflict' = conflict,
    duplicate' = duplicate,
    applied' = applied,
    recordCount' = recordCount,
    result' = "NONE",
    authorizedCommit' = authorizedCommit,
    confirmedCommit' = confirmedCommit,
    previewCommit' = previewCommit,
    conflictCommit' = conflictCommit,
    commitVersion' = commitVersion,
    rejectionVersion' = rejectionVersion,
    rejectionCount' = rejectionCount,
    duplicateVersion' = duplicateVersion,
    duplicateCount' = duplicateCount
  }

  action markConflict = all {
    hasPreview,
    version' = version,
    previewVersion' = previewVersion,
    hasPreview' = hasPreview,
    validPreview' = validPreview,
    authorized' = authorized,
    confirmed' = confirmed,
    conflict' = true,
    duplicate' = duplicate,
    applied' = applied,
    recordCount' = recordCount,
    result' = "NONE",
    authorizedCommit' = authorizedCommit,
    confirmedCommit' = confirmedCommit,
    previewCommit' = previewCommit,
    conflictCommit' = conflictCommit,
    commitVersion' = commitVersion,
    rejectionVersion' = rejectionVersion,
    rejectionCount' = rejectionCount,
    duplicateVersion' = duplicateVersion,
    duplicateCount' = duplicateCount
  }

  action advanceVersion = all {
    version < 2,
    version' = version + 1,
    previewVersion' = previewVersion,
    hasPreview' = hasPreview,
    validPreview' = validPreview,
    authorized' = authorized,
    confirmed' = confirmed,
    conflict' = conflict,
    duplicate' = duplicate,
    applied' = applied,
    recordCount' = recordCount,
    result' = "NONE",
    authorizedCommit' = authorizedCommit,
    confirmedCommit' = confirmedCommit,
    previewCommit' = previewCommit,
    conflictCommit' = conflictCommit,
    commitVersion' = commitVersion,
    rejectionVersion' = rejectionVersion,
    rejectionCount' = rejectionCount,
    duplicateVersion' = duplicateVersion,
    duplicateCount' = duplicateCount
  }

  action applyFresh = all {
    hasPreview and validPreview and authorized and confirmed
      and conflict == false and duplicate == false and applied == false
      and previewVersion == version and version < 2,
    version' = version + 1,
    previewVersion' = previewVersion,
    hasPreview' = hasPreview,
    validPreview' = validPreview,
    authorized' = authorized,
    confirmed' = confirmed,
    conflict' = conflict,
    duplicate' = duplicate,
    applied' = true,
    recordCount' = recordCount + 1,
    result' = "APPLIED",
    authorizedCommit' = authorized,
    confirmedCommit' = confirmed,
    previewCommit' = previewVersion == version,
    conflictCommit' = conflict,
    commitVersion' = version,
    rejectionVersion' = rejectionVersion,
    rejectionCount' = rejectionCount,
    duplicateVersion' = duplicateVersion,
    duplicateCount' = duplicateCount
  }

  action applyDuplicate = all {
    hasPreview and validPreview and authorized and confirmed
      and conflict == false and duplicate and previewVersion == version,
    version' = version,
    previewVersion' = previewVersion,
    hasPreview' = hasPreview,
    validPreview' = validPreview,
    authorized' = authorized,
    confirmed' = confirmed,
    conflict' = conflict,
    duplicate' = duplicate,
    applied' = applied,
    recordCount' = recordCount,
    result' = "ALREADY_APPLIED",
    authorizedCommit' = authorizedCommit,
    confirmedCommit' = confirmedCommit,
    previewCommit' = previewCommit,
    conflictCommit' = conflictCommit,
    commitVersion' = commitVersion,
    rejectionVersion' = rejectionVersion,
    rejectionCount' = rejectionCount,
    duplicateVersion' = version,
    duplicateCount' = recordCount
  }

  action applyRejected = all {
    hasPreview and (
      or(validPreview == false, authorized == false, confirmed == false, conflict, previewVersion != version)
    ),
    version' = version,
    previewVersion' = previewVersion,
    hasPreview' = hasPreview,
    validPreview' = validPreview,
    authorized' = authorized,
    confirmed' = confirmed,
    conflict' = conflict,
    duplicate' = duplicate,
    applied' = applied,
    recordCount' = recordCount,
    result' = "REJECTED",
    authorizedCommit' = authorizedCommit,
    confirmedCommit' = confirmedCommit,
    previewCommit' = previewCommit,
    conflictCommit' = conflictCommit,
    commitVersion' = commitVersion,
    rejectionVersion' = version,
    rejectionCount' = recordCount,
    duplicateVersion' = duplicateVersion,
    duplicateCount' = duplicateCount
  }

  action stutter = all {
    version' = version,
    previewVersion' = previewVersion,
    hasPreview' = hasPreview,
    validPreview' = validPreview,
    authorized' = authorized,
    confirmed' = confirmed,
    conflict' = conflict,
    duplicate' = duplicate,
    applied' = applied,
    recordCount' = recordCount,
    result' = result,
    authorizedCommit' = authorizedCommit,
    confirmedCommit' = confirmedCommit,
    previewCommit' = previewCommit,
    conflictCommit' = conflictCommit,
    commitVersion' = commitVersion,
    rejectionVersion' = rejectionVersion,
    rejectionCount' = rejectionCount,
    duplicateVersion' = duplicateVersion,
    duplicateCount' = duplicateCount
  }

  action step = any {
    previewMessage,
    authorize,
    confirmFact,
    markConflict,
    advanceVersion,
    applyFresh,
    applyDuplicate,
    applyRejected,
    stutter
  }

  val bounded = version >= 0 and version <= 2 and recordCount >= 0 and recordCount <= 1
  val committedOnlyAfterGates = or(
    applied == false,
    and(
      recordCount == 1,
      authorizedCommit,
      confirmedCommit,
      previewCommit,
      conflictCommit == false,
      commitVersion < version
    )
  )
  val rejectionIsAtomic =
    result != "REJECTED" or (version == rejectionVersion and recordCount == rejectionCount)
  val duplicateIsIdempotent =
    result != "ALREADY_APPLIED"
    or (recordCount == duplicateCount and version == duplicateVersion)

  val invariant = bounded and committedOnlyAfterGates and rejectionIsAtomic and duplicateIsIdempotent
}
