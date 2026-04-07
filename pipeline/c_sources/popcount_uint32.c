int popcount_uint32(int x) {
  unsigned int u = (unsigned int)x;
  int n = 0;
  while (u != 0) {
    if ((u & 1u) != 0) {
      n++;
    }
    u >>= 1u;
  }
  return n;
}
