int saturating_add32(int a, int b) {
  if (b >= 0) {
    if (a > 2147483647 - b) {
      return 2147483647;
    }
  } else {
    if (a < (-2147483647 - 1) - b) {
      return -2147483647 - 1;
    }
  }
  return a + b;
}
