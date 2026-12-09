import Std

structure Appointment where
  resource : Nat
  start : Nat
  finish : Nat

def compatible (a b : Appointment) : Prop :=
  a.resource ≠ b.resource ∨ a.finish ≤ b.start ∨ b.finish ≤ a.start

instance (a b : Appointment) : Decidable (compatible a b) :=
  inferInstanceAs (Decidable (_ ∨ _ ∨ _))

def reserve (a : Appointment) (booked : List Appointment) : List Appointment :=
  if booked.all (fun b => decide (compatible a b)) then a :: booked else booked

theorem reserve_preserves_no_overlap (a : Appointment) (booked : List Appointment)
    (safe : booked.Pairwise compatible) : (reserve a booked).Pairwise compatible := by
  unfold reserve
  split <;> rename_i fits
  · apply List.Pairwise.cons _ safe
    simpa using fits
  · exact safe

structure Snapshot where
  version : Nat
  booked : List Appointment

inductive Advance : Snapshot → Snapshot → Prop where
  | same (state) : Advance state state
  | write {initial state} (history : Advance initial state) (a : Appointment) :
      Advance initial ⟨state.version + 1, a :: state.booked⟩

theorem unchanged_at_same_version {before after : Snapshot} (history : Advance before after)
    (sameVersion : before.version = after.version) : before = after := by
  have equalOrNewer : before = after ∨ before.version < after.version := by
    clear sameVersion
    induction history with
    | same => exact Or.inl rfl
    | @write state _ _ ih =>
      apply Or.inr
      rcases ih with equal | newer
      · rw [equal]
        simp
      · exact Nat.lt_trans newer (Nat.lt_succ_self state.version)
  exact equalOrNewer.resolve_right (by omega)

theorem optimistic_commit_preserves_no_overlap
    (a : Appointment) {readState writeState : Snapshot}
    (history : Advance readState writeState)
    (sameVersion : readState.version = writeState.version)
    (fitsRead : ∀ b ∈ readState.booked, compatible a b)
    (safe : writeState.booked.Pairwise compatible) :
    (a :: writeState.booked).Pairwise compatible := by
  have sameState := unchanged_at_same_version history sameVersion
  apply List.Pairwise.cons _ safe
  rw [← sameState]
  exact fitsRead

#print axioms reserve_preserves_no_overlap
#print axioms optimistic_commit_preserves_no_overlap
