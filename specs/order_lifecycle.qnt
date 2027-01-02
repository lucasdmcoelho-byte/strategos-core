module order_lifecycle {
  // Finite order projection with total quantity 2 and at most one overfill.
  // Transitions are in effective event-time order; arrival/replay is out of scope.
  val totalQuantity = 2

  var executed: int
  var cancellationRequested: bool
  var cancelled: bool
  var afterCancelFill: bool
  var overfill: bool
  var rejectedUpdate: bool

  val pendingQuantity =
    if (cancelled) 0
    else if (executed < totalQuantity) totalQuantity - executed
    else 0

  val status =
    if (cancelled) "CANCELLED"
    else if (pendingQuantity == 0) "FILLED"
    else if (cancellationRequested) "CANCEL_REQUESTED"
    else if (executed > 0) "PARTIAL"
    else "SENT"

  action init = all {
    executed' = 0,
    cancellationRequested' = false,
    cancelled' = false,
    afterCancelFill' = false,
    overfill' = false,
    rejectedUpdate' = false
  }

  action requestCancel = all {
    cancelled == false,
    executed < totalQuantity,
    executed' = executed,
    cancellationRequested' = true,
    cancelled' = cancelled,
    afterCancelFill' = afterCancelFill,
    overfill' = overfill,
    rejectedUpdate' = rejectedUpdate
  }

  action cancel = all {
    cancelled == false,
    executed < totalQuantity,
    executed' = executed,
    cancellationRequested' = cancellationRequested,
    cancelled' = true,
    afterCancelFill' = afterCancelFill,
    overfill' = overfill,
    rejectedUpdate' = rejectedUpdate
  }

  action rejectUpdate = all {
    or(cancelled, executed >= totalQuantity),
    executed' = executed,
    cancellationRequested' = cancellationRequested,
    cancelled' = cancelled,
    afterCancelFill' = afterCancelFill,
    overfill' = overfill,
    rejectedUpdate' = true
  }

  action fillOne = all {
    executed < totalQuantity + 1,
    executed' = executed + 1,
    cancellationRequested' = cancellationRequested,
    cancelled' = cancelled,
    afterCancelFill' = or(afterCancelFill, cancelled),
    overfill' = or(overfill, executed + 1 > totalQuantity),
    rejectedUpdate' = rejectedUpdate
  }

  action stutter = all {
    executed' = executed,
    cancellationRequested' = cancellationRequested,
    cancelled' = cancelled,
    afterCancelFill' = afterCancelFill,
    overfill' = overfill,
    rejectedUpdate' = rejectedUpdate
  }

  action step = any {
    requestCancel,
    cancel,
    rejectUpdate,
    fillOne,
    stutter
  }

  val boundedQuantities = executed >= 0 and executed <= totalQuantity + 1
  val pendingIsBounded = pendingQuantity >= 0 and pendingQuantity <= totalQuantity
  val cancelClearsPending = or(cancelled == false, pendingQuantity == 0)
  val lateFillIsVisible = or(afterCancelFill == false, cancelled)
  val overfillIsVisible = executed <= totalQuantity or overfill
  val statusHasPrecedence =
    (status == "CANCELLED" implies cancelled)
    and (status == "FILLED" implies and(cancelled == false, pendingQuantity == 0))
    and (status == "CANCEL_REQUESTED" implies and(cancelled == false, cancellationRequested, pendingQuantity > 0))

  val invariant =
    boundedQuantities
    and pendingIsBounded
    and cancelClearsPending
    and lateFillIsVisible
    and overfillIsVisible
    and statusHasPrecedence
}
