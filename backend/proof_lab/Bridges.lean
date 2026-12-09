import Std

structure Bridge where
  id : Nat
  left : Nat
  right : Nat
  deriving DecidableEq, BEq

def Bridge.cross (edge : Bridge) (atLand : Nat) : Option Nat :=
  if atLand == edge.left then some edge.right
  else if atLand == edge.right then some edge.left
  else none

def canFinish : Nat → Nat → List Bridge → Bool
  | 0, _, remaining => remaining.isEmpty
  | fuel + 1, atLand, remaining =>
    remaining.any fun edge =>
      match edge.cross atLand with
      | some nextLand => canFinish fuel nextLand (remaining.erase edge)
      | none => false

def hasRoute (bridges : List Bridge) : Bool :=
  [0, 1, 2, 3].any fun start => canFinish bridges.length start bridges

def konigsberg : List Bridge :=
  [⟨1, 0, 1⟩, ⟨2, 0, 1⟩, ⟨3, 0, 2⟩, ⟨4, 0, 2⟩, ⟨5, 0, 3⟩, ⟨6, 1, 3⟩, ⟨7, 2, 3⟩]

def chooseBridges (mask : Nat) : List Bridge :=
  konigsberg.filter fun edge => mask.testBit (edge.id - 1)

theorem all_seven_bridges_have_no_route : hasRoute konigsberg = false := by decide

theorem removing_bridge_five_allows_a_route :
    hasRoute (konigsberg.filter fun b => b.id != 5) = true := by decide
