// Shift helpers shared by the admin Settings > Shifts tab.

// The middle of a shift ("09:00"-"18:00" -> "13:30"), also across
// midnight ("22:00"-"06:00" -> "02:00"). Used as a new shift's half-day
// time (the website's shift form asks for one); the app used to send a
// fixed 13:00, which is wrong for any shift not centred on lunch.
export function shiftMidpoint(start24, end24) {
  const toMin = (t) => {
    const [h, m] = String(t).split(":").map((x) => parseInt(x, 10) || 0);
    return h * 60 + m;
  };
  const s = toMin(start24);
  let e = toMin(end24);
  if (e <= s) e += 24 * 60;
  const mid = Math.round((s + (e - s) / 2)) % (24 * 60);
  return `${String(Math.floor(mid / 60)).padStart(2, "0")}:${String(mid % 60).padStart(2, "0")}`;
}
