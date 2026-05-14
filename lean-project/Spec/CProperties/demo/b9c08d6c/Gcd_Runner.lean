import Spec.Common
import Spec.CCommon
import Spec.CProperties.demo.b9c08d6c.Gcd
import Lean.Data.Json

open Lean (Json fromJson? toJson FromJson ToJson)
open Spec.CProperties.demo.b9c08d6c

/-
JSON-IPC harness for Gcd.

Input  (one JSON line per call):  [a, b]    -- two integers
Output (one JSON line per call):  <int>     -- the gcd result

Note: Int32 has no built-in FromJson instance in Lean.Data.Json. We
decode via the JSON number's integer payload and project into CInt32.
Out-of-range inputs (outside [INT32_MIN+1, INT32_MAX]) emit DECODE_ERROR
rather than crashing.
-/

namespace Spec.CProperties.demo.b9c08d6c.Runner

private instance : FromJson Int32 where
  fromJson?
    | .num n =>
      let i : Int := n.toFloat.toInt64.toInt
      if i < (-2147483647 : Int) then .error s!"int32 underflow: {i}"
      else if i > (2147483647 : Int) then .error s!"int32 overflow: {i}"
      else pure (Int32.ofInt i)
    | j => .error s!"expected number, got {j}"

private instance : ToJson Int32 where
  toJson n := toJson n.toInt

def step (line : String) : IO Unit := do
  let stdout ← IO.getStdout
  match Json.parse line with
  | .error e =>
    stdout.putStrLn (toJson s!"PARSE_ERROR: {e}").compress
  | .ok j =>
    match j with
    | .arr #[ja, jb] =>
      match (fromJson? ja : Except String Int32),
            (fromJson? jb : Except String Int32) with
      | .ok a, .ok b =>
        let output := Gcd a b
        stdout.putStrLn (toJson output).compress
      | _, _ =>
        stdout.putStrLn (toJson "DECODE_ERROR: failed to decode int32 input").compress
    | _ =>
      stdout.putStrLn (toJson "DECODE_ERROR: expected JSON array of 2 numbers").compress
  stdout.flush

end Spec.CProperties.demo.b9c08d6c.Runner

def main : IO Unit := do
  let stdin ← IO.getStdin
  let mut keepGoing := true
  while keepGoing do
    let line ← stdin.getLine
    let trimmed := line.trimAscii.toString
    if trimmed.isEmpty then
      keepGoing := false
    else
      Spec.CProperties.demo.b9c08d6c.Runner.step trimmed
