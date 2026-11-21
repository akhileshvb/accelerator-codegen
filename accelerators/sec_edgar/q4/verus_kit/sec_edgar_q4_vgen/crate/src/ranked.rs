// The cells of each (uom, stmt) a second time, in the order of their totals: one index per class keyed
// by the total's rank, then the group (sic, tlabel), so that a read can take the largest totals first.
use vstd::prelude::*;
use std::sync::Arc;
use verus_common::rel::pow2;
use verus_prooflib::ordered::{Index, Key, KeyView};
use crate::cells::*;
use crate::f64bits::*;
use crate::keys::*;
use crate::rec::*;

verus! {

pub open spec fn sic_bytes(x: i64) -> Seq<u8> {
    seq![(x as u64 >> 56) as u8, (x as u64 >> 48) as u8, (x as u64 >> 40) as u8, (x as u64 >> 32) as u8,
        (x as u64 >> 24) as u8, (x as u64 >> 16) as u8, (x as u64 >> 8) as u8, x as u64 as u8]
}

pub proof fn lemma_sic_bytes_inj(a: i64, b: i64)
    requires sic_bytes(a) == sic_bytes(b),
    ensures a == b,
{
    let (x, y) = (a as u64, b as u64);
    assert(sic_bytes(a)[0] == sic_bytes(b)[0] && sic_bytes(a)[1] == sic_bytes(b)[1] && sic_bytes(a)[2] == sic_bytes(b)[2]
        && sic_bytes(a)[3] == sic_bytes(b)[3] && sic_bytes(a)[4] == sic_bytes(b)[4] && sic_bytes(a)[5] == sic_bytes(b)[5]
        && sic_bytes(a)[6] == sic_bytes(b)[6] && sic_bytes(a)[7] == sic_bytes(b)[7]);
    assert(x == y) by (bit_vector)
        requires
            (x >> 56) as u8 == (y >> 56) as u8, (x >> 48) as u8 == (y >> 48) as u8, (x >> 40) as u8 == (y >> 40) as u8,
            (x >> 32) as u8 == (y >> 32) as u8, (x >> 24) as u8 == (y >> 24) as u8, (x >> 16) as u8 == (y >> 16) as u8,
            (x >> 8) as u8 == (y >> 8) as u8, x as u8 == y as u8;
    assert(a == b) by (bit_vector)
        requires a as u64 == b as u64;
}

/// Cells whose total is no double, or that the engine cannot aggregate, rank first; then the doubles from the largest.
pub open spec fn cell_rank(c: Cell) -> int {
    c.rank as int
}

/// The key of a cell in the ranked index of its class.
pub open spec fn rkey(c: Cell) -> KeyView {
    (cell_rank(c), sic_bytes(c.sic) + gkey(c.sic as int, opt_bytes(c.tlabel)).1)
}

pub proof fn lemma_rkey_inj(c: Cell, d: Cell)
    requires rkey(c) == rkey(d),
    ensures c.sic == d.sic, opt_bytes(c.tlabel) == opt_bytes(d.tlabel),
{
    let (a, b) = (gkey(c.sic as int, opt_bytes(c.tlabel)).1, gkey(d.sic as int, opt_bytes(d.tlabel)).1);
    assert((sic_bytes(c.sic) + a).take(8) =~= sic_bytes(c.sic));
    assert((sic_bytes(d.sic) + b).take(8) =~= sic_bytes(d.sic));
    lemma_sic_bytes_inj(c.sic, d.sic);
    assert((sic_bytes(c.sic) + a).skip(8) =~= a);
    assert((sic_bytes(d.sic) + b).skip(8) =~= b);
    lemma_gkey_inj(c.sic as int, opt_bytes(c.tlabel), d.sic as int, opt_bytes(d.tlabel));
}

/// A cell ranked after the first is a double, and safe.
pub proof fn lemma_cell_rank_range(c: Cell)
    requires cell_derived(c),
    ensures cell_rank(c) > i64::MIN ==> (c.bits_t is Some && c.safe && cell_rank(c) == f64_rank(c.bits_t->0)),
{
}

/// The cells the ranked indexes hold: those that can be a row of the answer and those the engine cannot aggregate.
pub open spec fn indexed(c: Cell) -> bool {
    c.nciks >= 2 || !c.safe
}

pub open spec fn indexed_opt(o: Option<Cell>) -> Option<Cell> {
    match o { Some(c) if indexed(c) => o, _ => None }
}

pub fn indexed_exec(c: &Cell) -> (r: bool)
    ensures r == indexed(*c),
{
    c.nciks >= 2 || !c.safe
}

/// The ranked entry of a class, if any.
pub open spec fn rank_at(r: Index<Index<Cell>>, uom: Seq<u8>, stmt: Seq<u8>, k: KeyView) -> Option<Cell> {
    match r.at(key2(uom, stmt)) { Some(ri) => ri.at(k), None => None }
}

/// The ranked indexes hold exactly the stored cells, each under its rank key.
#[verifier::opaque]
pub open spec fn rank_rep(g: Index<Index<Cell>>, r: Index<Index<Cell>>) -> bool {
    &&& r.wf()
    &&& forall|k: KeyView| #[trigger] r.at(k) is Some ==> r.at(k)->0.wf()
    &&& forall|u: Seq<u8>, st: Seq<u8>, sc: int, tl: Option<Seq<u8>>| #[trigger] cell_at(g, u, st, sc, tl) is Some && indexed(cell_at(g, u, st, sc, tl)->0) ==>
            rank_at(r, u, st, rkey(cell_at(g, u, st, sc, tl)->0)) == cell_at(g, u, st, sc, tl)
    &&& forall|u: Seq<u8>, st: Seq<u8>, k: KeyView| #[trigger] rank_at(r, u, st, k) is Some ==> {
            let c = rank_at(r, u, st, k)->0;
            k == rkey(c) && cell_at(g, u, st, c.sic as int, opt_bytes(c.tlabel)) == Some(c) && indexed(c)
        }
}

/// The key of a cell in its class's ranked index.
pub fn rank_key(c: &Cell) -> (k: Key)
    ensures k.view() == rkey(*c),
{
    let number: i64 = c.rank;
    let mut text: Vec<u8> = Vec::new();
    let x = c.sic as u64;
    text.push((x >> 56) as u8);
    text.push((x >> 48) as u8);
    text.push((x >> 40) as u8);
    text.push((x >> 32) as u8);
    text.push((x >> 24) as u8);
    text.push((x >> 16) as u8);
    text.push((x >> 8) as u8);
    text.push(x as u8);
    proof { assert(text@ =~= sic_bytes(c.sic)); }
    text.push(if c.tlabel.is_some() { 1 } else { 0 });
    if let Some(b) = &c.tlabel {
        let mut i: usize = 0;
        while i < b.len()
            invariant
                i <= b.len(),
                text@ == sic_bytes(c.sic) + seq![1u8] + b@.take(i as int),
            decreases b.len() - i,
        {
            text.push(b[i]);
            proof { assert(text@ =~= sic_bytes(c.sic) + seq![1u8] + b@.take(i as int + 1)); }
            i += 1;
        }
        proof { assert(b@.take(b.len() as int) =~= b@); }
    }
    proof { assert(text@ =~= sic_bytes(c.sic) + gkey(c.sic as int, opt_bytes(c.tlabel)).1); }
    Key::composite(number, text)
}


/// The ranked indexes are well formed.
pub proof fn lemma_rank_wf(g: Index<Index<Cell>>, r: Index<Index<Cell>>)
    requires rank_rep(g, r),
    ensures r.wf(), forall|k: KeyView| #[trigger] r.at(k) is Some ==> r.at(k)->0.wf(),
{
    reveal(rank_rep);
}

pub open spec fn arc_cell(a: &Option<Arc<Cell>>) -> Option<Cell> {
    match a { Some(x) => Some(**x), None => None }
}

/// The ranked indexes after a class's cell old gives way to new.
pub open spec fn rank_swapped(r0: Index<Index<Cell>>, r1: Index<Index<Cell>>, ok: KeyView, old: Option<Cell>, new: Option<Cell>) -> bool {
    &&& r1.wf()
    &&& forall|k: KeyView| #[trigger] r1.at(k) is Some ==> r1.at(k)->0.wf()
    &&& forall|k: KeyView| k != ok ==> #[trigger] r1.at(k) == r0.at(k)
    &&& r1.at(ok) is Some
    &&& forall|kk: KeyView| #[trigger] r1.at(ok)->0.at(kk) == (
        if new is Some && kk == rkey(new->0) { new }
        else if old is Some && kk == rkey(old->0) { None }
        else { match r0.at(ok) { Some(ri) => ri.at(kk), None => None } })
}

/// Replace the ranked entry of a cell by that of its successor (either may be absent).
pub fn rank_swap(r: &mut Index<Index<Cell>>, ok: &Key, prev: &Option<Arc<Cell>>, next: &Option<Arc<Cell>>)
    requires
        old(r).wf(),
        forall|k: KeyView| #[trigger] old(r).at(k) is Some ==> old(r).at(k)->0.wf(),
    ensures
        rank_swapped(*old(r), *final(r), ok.view(), arc_cell(prev), arc_cell(next)),
{
    let ghost r0 = *r;
    let mut ri: Index<Cell> = match r.get(ok) {
        Some(a) => (*a).share(),
        None => Index::new(),
    };
    let ghost ri0 = ri;
    proof {
        match r0.at(ok.view()) {
            Some(i0) => {
                assert forall|kk: KeyView| ri0.at(kk) == i0.at(kk) by {}
            },
            None => {
                assert forall|kk: KeyView| ri0.at(kk).is_none() by {}
            },
        }
    }
    if let Some(a) = prev {
        let k = rank_key(&**a);
        ri.remove(&k);
    }
    if let Some(a) = next {
        let k = rank_key(&**a);
        ri.put(k, a.clone());
    }
    r.put(ok.share(), Arc::new(ri));
}


/// Every cell is stored under its own group.
pub open spec fn cells_keyed(g: Index<Index<Cell>>) -> bool {
    forall|u: Seq<u8>, st: Seq<u8>, sc: int, tl: Option<Seq<u8>>| #[trigger] cell_at(g, u, st, sc, tl) is Some ==>
        cell_at(g, u, st, sc, tl)->0.sic as int == sc && opt_bytes(cell_at(g, u, st, sc, tl)->0.tlabel) == tl
}

/// The ranked indexes still hold exactly the cells after one group's cell is replaced.
pub proof fn lemma_rank_step(g0: Index<Index<Cell>>, g1: Index<Index<Cell>>, r0: Index<Index<Cell>>, r1: Index<Index<Cell>>,
    uom: Seq<u8>, stmt: Seq<u8>, sic: int, tl: Option<Seq<u8>>, prev: Option<Cell>, next: Option<Cell>)
    requires
        rank_rep(g0, r0),
        cells_keyed(g0),
        prev == cell_at(g0, uom, stmt, sic, tl),
        rank_swapped(r0, r1, key2(uom, stmt), indexed_opt(prev), indexed_opt(next)),
        forall|u: Seq<u8>, st: Seq<u8>, sc: int, tl2: Option<Seq<u8>>| #[trigger] cell_at(g1, u, st, sc, tl2) ==
            if u == uom && st == stmt && sc == sic && tl2 == tl { next } else { cell_at(g0, u, st, sc, tl2) },
        next is Some ==> next->0.sic as int == sic && opt_bytes(next->0.tlabel) == tl,
    ensures
        rank_rep(g1, r1),
{
    reveal(rank_rep);
    let ok = key2(uom, stmt);
    let (pp, np) = (indexed_opt(prev), indexed_opt(next));
    assert forall|u: Seq<u8>, st: Seq<u8>, sc: int, tl2: Option<Seq<u8>>| #[trigger] cell_at(g1, u, st, sc, tl2) is Some && indexed(cell_at(g1, u, st, sc, tl2)->0) implies
        rank_at(r1, u, st, rkey(cell_at(g1, u, st, sc, tl2)->0)) == cell_at(g1, u, st, sc, tl2) by {
        let c = cell_at(g1, u, st, sc, tl2)->0;
        if key2(u, st) == ok {
            lemma_key2_inj(u, st, uom, stmt);
            if sc == sic && tl2 == tl {
                assert(c == next->0);
                assert(np == Some(c));
            } else {
                assert(cell_at(g0, u, st, sc, tl2) == Some(c));
                assert(c.sic as int == sc && opt_bytes(c.tlabel) == tl2);
                let kk = rkey(c);
                if np is Some && kk == rkey(np->0) {
                    lemma_rkey_inj(c, np->0);
                }
                if pp is Some && kk == rkey(pp->0) {
                    lemma_rkey_inj(c, pp->0);
                    assert(pp->0.sic as int == sic && opt_bytes(pp->0.tlabel) == tl);
                }
                assert(rank_at(r0, u, st, kk) == Some(c));
            }
        } else {
            assert(u != uom || st != stmt);
            assert(cell_at(g1, u, st, sc, tl2) == cell_at(g0, u, st, sc, tl2));
            assert(r1.at(key2(u, st)) == r0.at(key2(u, st)));
        }
    }
    assert forall|u: Seq<u8>, st: Seq<u8>, k: KeyView| #[trigger] rank_at(r1, u, st, k) is Some implies {
        let c = rank_at(r1, u, st, k)->0;
        k == rkey(c) && cell_at(g1, u, st, c.sic as int, opt_bytes(c.tlabel)) == Some(c) && indexed(c)
    } by {
        let c = rank_at(r1, u, st, k)->0;
        if key2(u, st) == ok {
            lemma_key2_inj(u, st, uom, stmt);
            if np is Some && k == rkey(np->0) {
                assert(c == np->0);
            } else {
                assert(rank_at(r0, u, st, k) == Some(c));
                if c.sic as int == sic && opt_bytes(c.tlabel) == tl {
                    assert(prev == Some(c));
                    assert(pp == Some(c));
                }
            }
        } else {
            assert(r1.at(key2(u, st)) == r0.at(key2(u, st)));
            assert(u != uom || st != stmt);
        }
    }
}

/// Shared versions of the groups and their ranked indexes are represented as the originals are.
pub proof fn lemma_rank_share(g: Index<Index<Cell>>, g2: Index<Index<Cell>>, r: Index<Index<Cell>>, r2: Index<Index<Cell>>)
    requires
        rank_rep(g, r),
        r2.wf(),
        forall|k: KeyView| #[trigger] g2.at(k) == g.at(k),
        forall|k: KeyView| #[trigger] r2.at(k) == r.at(k),
    ensures
        rank_rep(g2, r2),
{
    reveal(rank_rep);
    assert forall|u: Seq<u8>, st: Seq<u8>, sc: int, tl: Option<Seq<u8>>| #[trigger] cell_at(g2, u, st, sc, tl) == cell_at(g, u, st, sc, tl) by {}
    assert forall|u: Seq<u8>, st: Seq<u8>, k: KeyView| #[trigger] rank_at(r2, u, st, k) == rank_at(r, u, st, k) by {}
}


/// Empty groups and empty ranked indexes are represented.
pub proof fn lemma_rank_empty(g: Index<Index<Cell>>, r: Index<Index<Cell>>)
    requires
        r.wf(),
        forall|k: KeyView| #[trigger] r.at(k) is None,
        forall|u: Seq<u8>, st: Seq<u8>, sc: int, tl: Option<Seq<u8>>| #[trigger] cell_at(g, u, st, sc, tl) is None,
    ensures
        rank_rep(g, r),
{
    reveal(rank_rep);
    assert forall|u: Seq<u8>, st: Seq<u8>, k: KeyView| #[trigger] rank_at(r, u, st, k) is None by {}
}

}
