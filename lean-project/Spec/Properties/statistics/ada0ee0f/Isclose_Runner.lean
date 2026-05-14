import Spec.Common
import Spec.Properties.statistics.ada0ee0f.Isclose
import Lean.Data.Json

open Lean (Json fromJson? toJson FromJson ToJson)
open Spec.Properties.statistics.ada0ee0f

/-
JSON-IPC harness for Isclose.

Input (one JSON line per call):
  [a, b, rel_tol, abs_tol]   -- four JSON numbers (finite floats)

Output (one JSON line per call):
  true | false                -- JSON boolean

Note: FromJson Float is implemented below because Lean.Data.Json does not
      ship a built-in instance for Float. We decode via the JSON number's
      toString and then parse with String.toFloat?.
-/

namespace Spec.Properties.statistics.ada0ee0f.Runner

private instance : FromJson Float where
  fromJson?
    | .num n => pure n.toFloat
    | j => .error s!"expected number, got {j}"

def step (line : String) : IO Unit := do
  let stdout ← IO.getStdout
  match Json.parse line with
  | .error e =>
    stdout.putStrLn (toJson s!"PARSE_ERROR: {e}").compress
  | .ok j =>
    match j with
    | .arr #[ja, jb, jRelTol, jAbsTol] =>
      match (fromJson? ja : Except String Float),
            (fromJson? jb : Except String Float),
            (fromJson? jRelTol : Except String Float),
            (fromJson? jAbsTol : Except String Float) with
      | .ok a, .ok b, .ok relTol, .ok absTol =>
        let output := Isclose a b relTol absTol
        stdout.putStrLn (toJson output).compress
      | _, _, _, _ =>
        stdout.putStrLn (toJson "DECODE_ERROR: failed to decode float input").compress
    | _ =>
      stdout.putStrLn (toJson "DECODE_ERROR: expected JSON array of 4 numbers").compress
  stdout.flush

end Spec.Properties.statistics.ada0ee0f.Runner

def main : IO Unit := do
  let stdin ← IO.getStdin
  let mut keepGoing := true
  while keepGoing do
    let line ← stdin.getLine
    let trimmed : String := line.trimAscii.toString
    if trimmed.isEmpty then
      keepGoing := false
    else
      Spec.Properties.statistics.ada0ee0f.Runner.step trimmed
