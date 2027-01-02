module treasury_commitment {
  // Quantity-only abstraction of reservation, cancellation and late fills.
  val authorizedQuantity = 2

  var executed: int
  var openQuantity: int
  var pendingQuantity: int
  var cancellationRequested: bool
  var cancelled: bool
  var updateAfterCancel: bool
  var updateOnFilledOrder: bool
  var fillAfterCancel: bool
  var fillAboveAuthorizedBalance: bool

  action init = all {
    executed' = 0,
    openQuantity' = 0,
    pendingQuantity' = authorizedQuantity,
    cancellationRequested' = false,
    cancelled' = false,
    updateAfterCancel' = false,
    updateOnFilledOrder' = false,
    fillAfterCancel' = false,
    fillAboveAuthorizedBalance' = false
  }

  action requestCancel = all {
    cancelled == false,
    pendingQuantity > 0,
    executed' = executed,
    openQuantity' = openQuantity,
    pendingQuantity' = pendingQuantity,
    cancellationRequested' = true,
    cancelled' = cancelled,
    updateAfterCancel' = updateAfterCancel,
    updateOnFilledOrder' = updateOnFilledOrder,
    fillAfterCancel' = fillAfterCancel,
    fillAboveAuthorizedBalance' = fillAboveAuthorizedBalance
  }

  action updateAfterCancellation = all {
    cancelled,
    executed' = executed,
    openQuantity' = openQuantity,
    pendingQuantity' = pendingQuantity,
    cancellationRequested' = cancellationRequested,
    cancelled' = cancelled,
    updateAfterCancel' = true,
    updateOnFilledOrder' = updateOnFilledOrder,
    fillAfterCancel' = fillAfterCancel,
    fillAboveAuthorizedBalance' = fillAboveAuthorizedBalance
  }

  action updateAfterFill = all {
    cancelled == false,
    pendingQuantity == 0,
    executed' = executed,
    openQuantity' = openQuantity,
    pendingQuantity' = pendingQuantity,
    cancellationRequested' = cancellationRequested,
    cancelled' = cancelled,
    updateAfterCancel' = updateAfterCancel,
    updateOnFilledOrder' = true,
    fillAfterCancel' = fillAfterCancel,
    fillAboveAuthorizedBalance' = fillAboveAuthorizedBalance
  }

  action confirmCancel = all {
    cancelled == false,
    pendingQuantity > 0,
    executed' = executed,
    openQuantity' = openQuantity,
    pendingQuantity' = 0,
    cancellationRequested' = cancellationRequested,
    cancelled' = true,
    updateAfterCancel' = updateAfterCancel,
    updateOnFilledOrder' = updateOnFilledOrder,
    fillAfterCancel' = fillAfterCancel,
    fillAboveAuthorizedBalance' = fillAboveAuthorizedBalance
  }

  action fillOne = all {
    executed < authorizedQuantity + 1,
    executed' = executed + 1,
    openQuantity' = openQuantity + 1,
    pendingQuantity' = if (pendingQuantity > 0) pendingQuantity - 1 else 0,
    cancellationRequested' = cancellationRequested,
    cancelled' = cancelled,
    updateAfterCancel' = updateAfterCancel,
    updateOnFilledOrder' = updateOnFilledOrder,
    fillAfterCancel' = or(fillAfterCancel, cancelled),
    fillAboveAuthorizedBalance' = or(fillAboveAuthorizedBalance, pendingQuantity == 0)
  }

  action stutter = all {
    executed' = executed,
    openQuantity' = openQuantity,
    pendingQuantity' = pendingQuantity,
    cancellationRequested' = cancellationRequested,
    cancelled' = cancelled,
    updateAfterCancel' = updateAfterCancel,
    updateOnFilledOrder' = updateOnFilledOrder,
    fillAfterCancel' = fillAfterCancel,
    fillAboveAuthorizedBalance' = fillAboveAuthorizedBalance
  }

  action step = any {
    requestCancel,
    updateAfterCancellation,
    updateAfterFill,
    confirmCancel,
    fillOne,
    stutter
  }

  val boundedQuantities =
    executed >= 0 and executed <= authorizedQuantity + 1
    and openQuantity == executed
    and pendingQuantity >= 0 and pendingQuantity <= authorizedQuantity

  val cancellationClearsPending = or(cancelled == false, pendingQuantity == 0)
  val lateFillIsVisible = or(fillAfterCancel == false, cancelled)
  val overfillIsVisible = or(executed <= authorizedQuantity, fillAboveAuthorizedBalance)
  val rejectedUpdatesAreVisible =
    and(or(updateAfterCancel == false, cancelled), or(updateOnFilledOrder == false, pendingQuantity == 0))

  val invariant =
    boundedQuantities
    and cancellationClearsPending
    and lateFillIsVisible
    and overfillIsVisible
    and rejectedUpdatesAreVisible
}
