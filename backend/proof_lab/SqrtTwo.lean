import Std

private theorem even_of_square_eq_double (x k : Nat) (h : x * x = 2 * k) :
    2 ∣ x := by
  have hm := Nat.mul_mod x x 2
  rw [h] at hm
  have hz : (2 * k) % 2 = 0 := by omega
  rw [hz] at hm
  by_cases he : x % 2 = 0
  · exact Nat.dvd_of_mod_eq_zero he
  · have ho : x % 2 = 1 := by omega
    rw [ho] at hm
    contradiction

-- A fraction in lowest terms cannot square to two.
theorem sqrtTwoIrrational (a b : Nat) (lowest : a.gcd b = 1) :
    a * a ≠ 2 * (b * b) := by
  intro squared
  have ha : 2 ∣ a := by
    exact even_of_square_eq_double a (b * b) squared
  obtain ⟨c, rfl⟩ := ha
  have scaled : 2 * (2 * (c * c)) = 2 * (b * b) := by
    calc
      _ = (2 * c) * (2 * c) := by ac_rfl
      _ = _ := squared
  have hb : 2 ∣ b := even_of_square_eq_double b (c * c) (by omega)
  have common : 2 ∣ (2 * c).gcd b := Nat.dvd_gcd ⟨c, rfl⟩ hb
  rw [lowest] at common
  omega
