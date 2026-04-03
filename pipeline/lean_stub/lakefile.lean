import Lake
open Lake DSL

require mathlib from git
  "https://github.com/leanprover-community/mathlib4.git" @ "v4.15.0"

package lean_stub where

lean_lib LeanStub where
  roots := #[`LeanStub]
