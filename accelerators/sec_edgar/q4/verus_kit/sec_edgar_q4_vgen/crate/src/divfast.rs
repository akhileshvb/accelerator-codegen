// Division of a Wide by a count, limb by limb when the count fits a word.
use vstd::prelude::*;
use verus_common::rel::*;
use verus_prooflib::wide::Wide;
use crate::numeric::*;

verus! {

/// e / k rounded to an integer (halves away from zero).
pub fn div_round_fast(e: &Wide, k: &Wide) -> (q: Wide)
    requires k@ >= 1,
    ensures
        2 * abs(q@ * k@ - e@) <= k@,
        abs(q@) <= abs(e@),
{
    match k.to_i128() {
        Some(kv) if kv >= 1 && kv <= 0xffff_ffff_ffff_ffffi128 => {
            let neg = e.is_neg();
            let m = if neg { e.neg() } else { e.dup() };
            let (qw, r) = m.divmod_u64(kv as u64);
            let up = (r as u128) * 2 >= kv as u128;
            let qq = if up { qw.add(&Wide::from_i128(1)) } else { qw.dup() };
            let out = if neg { qq.neg() } else { qq.dup() };
            proof {
                let (mm, ee, kk, rr) = (m@, e@, k@, r as int);
                assert(mm == abs(ee));
                assert(mm == qw@ * kk + rr);
                if up {
                    assert(2 * abs(qq@ * kk - mm) <= kk) by (nonlinear_arith)
                        requires qq@ == qw@ + 1, mm == qw@ * kk + rr, 0 <= rr < kk, 2 * rr >= kk;
                } else {
                    assert(2 * abs(qq@ * kk - mm) <= kk) by (nonlinear_arith)
                        requires qq@ == qw@, mm == qw@ * kk + rr, 0 <= rr < kk, 2 * rr < kk;
                }
                assert(qq@ >= 0);
                assert(qq@ <= mm) by (nonlinear_arith)
                    requires qq@ >= 0, 2 * abs(qq@ * kk - mm) <= kk, kk >= 1, mm >= 0;
                if neg {
                    assert(out@ == -qq@);
                    assert(ee == -mm);
                    assert(out@ * kk - ee == -(qq@ * kk - mm)) by (nonlinear_arith) requires out@ == -qq@, ee == -mm;
                } else {
                    assert(out@ == qq@);
                    assert(ee == mm);
                }
                assert(abs(out@) == qq@);
            }
            out
        },
        _ => div_round(e, k),
    }
}

}
