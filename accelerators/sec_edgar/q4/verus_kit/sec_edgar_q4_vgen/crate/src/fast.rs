// The answer of a wide range from the ranked cells: the first five hundred groups of the range in the
// order of their totals, the rest of the answer left unread.
use vstd::prelude::*;
use std::sync::Arc;
use verus_prooflib::wide::Wide;
use verus_common::rel::*;
use verus_common::sums::*;
use verus_prooflib::float::*;
use verus_prooflib::ordered::{Index, Key, KeyView, key_lt, ordered_rows, lemma_key_order};
use crate::answer::*;
use crate::cells::*;
use crate::engine::*;
use crate::f64bits::*;
use crate::facts::*;
use crate::gen_obligations::*;
use crate::gen_spec::*;
use crate::numeric::*;
use crate::keys::*;
use crate::ranked::*;
use crate::rec::*;
use crate::top::*;

verus! {

/// The row of a group beyond the answer's first rows: its average is the integer quotient.
pub open spec fn cell_row(p: Params, c: Cell) -> OutRow {
    OutRow {
        sic: Some(c.sic as int),
        tlabel: opt_bytes(c.tlabel),
        stmt: Some(p.p3),
        num_companies: c.nciks as int,
        total_value: Some(c.cv_t@),
        avg_value: Some(choose|q: int| quot_ok(c.sum@, c.count@, q)),
    }
}

/// The row is the group of the cell with its total.
pub open spec fn row_of_cell(row: OutRow, c: Cell, p: Params) -> bool {
    row.sic == Some(c.sic as int) && row.tlabel == opt_bytes(c.tlabel) && row.stmt == Some(p.p3) && row.total_value == Some(c.cv_t@)
}

/// A stored group of the range with at least two companies is a row of the answer.
pub proof fn lemma_cell_row_ok(db: Db, p: Params, c: Cell)
    requires
        cell_facts(db, p, c.sic as int, opt_bytes(c.tlabel), c.count@, c.sum@, c.abs@, c.nciks as int),
        c.nciks >= 2,
        rounded_as(c.sum@, c.cv_t@, c.bits_t),
    ensures
        row_ok(db, p, cell_row(p, c)),
{
    let (gs, gt) = (Some(c.sic as int), opt_bytes(c.tlabel));
    let (cnt, e, a) = (c.count@, c.sum@, c.abs@);
    assert(cnt >= 2);
    lemma_exists_quot(e, cnt);
    let q = choose|q: int| quot_ok(e, cnt, q);
    let r = cell_row(p, c);
    assert(r.avg_value == Some(q));
    assert(group_count(db, p, gs, gt, Some(p.p3)) == cnt);
    assert(group_sum(db, p, gs, gt, Some(p.p3), tuple_one()) == cnt);
    assert(group_sum(db, p, gs, gt, Some(p.p3), tuple_value()) == e);
    assert(group_sum(db, p, gs, gt, Some(p.p3), tuple_magnitude()) == a);
    assert(abs(e) <= a);
    match c.bits_t {
        Some(b) => { lemma_rounded_within(b, e, a, cnt - 1); },
        None => {},
    }
    assert(float_within(c.cv_t@, e, a, cnt - 1));
    lemma_avg_within(q, q, e, a, cnt);
    assert(float_within_div(q * cnt, e, a, cnt - 1 + 1, cnt));
    assert(row_ok(db, p, r));
}


/// What the walk's cut leaves of a class's ranked cells: the counted cells in the order of their totals.
pub proof fn lemma_top_cells(g: Index<Index<Cell>>, r: Index<Index<Cell>>, tot: Tot, ri: Index<Cell>, p: Params, m: int)
    requires
        rep(g, tot),
        rank_rep(g, r),
        r.at(key2(p.p4, p.p3)) == Some(ri),
        0 <= m <= ri.entries().len(),
        forall|i: int| 0 <= i < m && in_sics(#[trigger] ri.entries()[i].1, p) ==> cell_rank(ri.entries()[i].1) > i64::MIN,
        m == ri.entries().len() || (m > 0 && cell_rank(ri.entries()[m - 1].1) > i64::MIN
            && forall|j: int| m <= j < ri.entries().len() ==> cell_rank(#[trigger] ri.entries()[j].1) >= cell_rank(ri.entries()[m - 1].1)),
    ensures ({
        let full_cells = qual_cells(ri.entries(), p);
        &&& full_cells == qual_cells(ri.entries().take(m), p) + qual_cells(ri.entries().skip(m), p)
        &&& forall|c: Cell| #[trigger] full_cells.contains(c) ==> {
            &&& qualifies(c, p)
            &&& cell_at(g, p.p4, p.p3, c.sic as int, opt_bytes(c.tlabel)) == Some(c)
            &&& cell_derived(c)
        }
        &&& forall|a: int, b: int| 0 <= a < b < full_cells.len() ==> full_cells[a].cv_t@ >= full_cells[b].cv_t@
        &&& forall|a: int, b: int| 0 <= a < b < full_cells.len() ==> !same_cell_group(full_cells[a], full_cells[b])
        &&& forall|sc: int, tl: Option<Seq<u8>>| #[trigger] cell_at(g, p.p4, p.p3, sc, tl) is Some && qualifies(cell_at(g, p.p4, p.p3, sc, tl)->0, p) ==>
            full_cells.contains(cell_at(g, p.p4, p.p3, sc, tl)->0)
        &&& forall|sc: int, tl: Option<Seq<u8>>| p.p1 <= sc <= p.p2 && #[trigger] cell_at(g, p.p4, p.p3, sc, tl) is Some ==>
            cell_at(g, p.p4, p.p3, sc, tl)->0.safe
    }),
{
    reveal(rank_rep);
    broadcast use vstd::seq_lib::group_seq_properties;
    let es = ri.entries();
    lemma_class_entries(g, r, tot, p.p4, p.p3, ri);
    let full_cells = qual_cells(es, p);
    lemma_qual_split(es, m, p);
    lemma_qual_mem(es, p);
    lemma_qual_ranks(es, p);
    lemma_qual_distinct(es, p);
    // a cell of the range ranks after the first rank
    assert forall|i: int| 0 <= i < es.len() && in_sics(#[trigger] es[i].1, p) implies cell_rank(es[i].1) > i64::MIN by {
        if i >= m {
            assert(key_lt(es[m - 1].0, es[i].0));
        }
    }
    assert forall|c: Cell| #[trigger] full_cells.contains(c) implies {
        &&& qualifies(c, p)
        &&& cell_at(g, p.p4, p.p3, c.sic as int, opt_bytes(c.tlabel)) == Some(c)
        &&& cell_derived(c)
        &&& cell_rank(c) > i64::MIN
    } by {
        let i = choose|i: int| 0 <= i < es.len() && es[i].1 == c && qualifies(c, p);
        assert(in_sics(es[i].1, p));
    }
    assert forall|a: int, b: int| 0 <= a < b < full_cells.len() implies full_cells[a].cv_t@ >= full_cells[b].cv_t@ by {
        let (ca, cb) = (full_cells[a], full_cells[b]);
        assert(full_cells.contains(ca) && full_cells.contains(cb));
        lemma_cell_rank_range(ca);
        lemma_cell_rank_range(cb);
        lemma_f64_rank_order(ca.bits_t->0, cb.bits_t->0);
    }
    lemma_rep_keyed(g, tot);
    ri.map_model();
    assert forall|sc: int, tl: Option<Seq<u8>>| #[trigger] cell_at(g, p.p4, p.p3, sc, tl) is Some && indexed(cell_at(g, p.p4, p.p3, sc, tl)->0) implies
        es.contains((rkey(cell_at(g, p.p4, p.p3, sc, tl)->0), cell_at(g, p.p4, p.p3, sc, tl)->0)) by {
        let c = cell_at(g, p.p4, p.p3, sc, tl)->0;
        assert(rank_at(r, p.p4, p.p3, rkey(c)) == Some(c));
        assert(ri.at(rkey(c)) == Some(c));
    }
    assert forall|sc: int, tl: Option<Seq<u8>>| #[trigger] cell_at(g, p.p4, p.p3, sc, tl) is Some && qualifies(cell_at(g, p.p4, p.p3, sc, tl)->0, p) implies
        full_cells.contains(cell_at(g, p.p4, p.p3, sc, tl)->0) by {
        let c = cell_at(g, p.p4, p.p3, sc, tl)->0;
        assert(indexed(c));
        let i = choose|i: int| 0 <= i < es.len() && es[i] == (rkey(c), c);
        assert(es[i].1 == c);
    }
    assert forall|sc: int, tl: Option<Seq<u8>>| p.p1 <= sc <= p.p2 && #[trigger] cell_at(g, p.p4, p.p3, sc, tl) is Some implies
        cell_at(g, p.p4, p.p3, sc, tl)->0.safe by {
        let c = cell_at(g, p.p4, p.p3, sc, tl)->0;
        if indexed(c) {
            assert(es.contains((rkey(c), c)));
            let i = choose|i: int| 0 <= i < es.len() && es[i] == (rkey(c), c);
            assert(es[i].1 == c);
            assert(cell_derived(c)) by { lemma_cell_derived(g, tot, p.p4, p.p3, c); }
            assert(in_sics(c, p));
            lemma_cell_rank_range(c);
        }
    }
}

/// The first rows read from the ranked cells are the start of a full answer whose other rows follow in the cells' order.
pub proof fn lemma_top_answer(db: Db, p: Params, g: Index<Index<Cell>>, r: Index<Index<Cell>>, ri: Index<Cell>, m: int, limited: Seq<OutRow>)
    requires
        rep(g, tot_db(db)),
        rank_rep(g, r),
        r.at(key2(p.p4, p.p3)) == Some(ri),
        0 <= m <= ri.entries().len(),
        limited.len() <= ANSWER_ROWS,
        m == ri.entries().len() || limited.len() == ANSWER_ROWS,
        limited.len() == qual_cells(ri.entries().take(m), p).len(),
        forall|j: int| 0 <= j < limited.len() ==> row_ok(db, p, #[trigger] limited[j]),
        forall|j: int| 0 <= j < limited.len() ==> row_of_cell(#[trigger] limited[j], qual_cells(ri.entries().take(m), p)[j], p),
        forall|i: int| 0 <= i < m && in_sics(#[trigger] ri.entries()[i].1, p) ==> cell_rank(ri.entries()[i].1) > i64::MIN,
        m == ri.entries().len() || (m > 0 && cell_rank(ri.entries()[m - 1].1) > i64::MIN
            && forall|j: int| m <= j < ri.entries().len() ==> cell_rank(#[trigger] ri.entries()[j].1) >= cell_rank(ri.entries()[m - 1].1)),
    ensures
        query_result(db, p, limited),
{
    broadcast use vstd::seq_lib::group_seq_properties;
    let es = ri.entries();
    lemma_top_cells(g, r, tot_db(db), ri, p, m);
    let full_cells = qual_cells(es, p);
    let head = qual_cells(es.take(m), p);
    let tail = qual_cells(es.skip(m), p);
    let n = head.len();
    assert(full_cells == head + tail);
    lemma_cells_safe(db, p, g);
    let tail_rows = tail.map_values(|c: Cell| cell_row(p, c));
    let full = limited + tail_rows;
    assert(full.len() == n + tail.len());
    assert forall|k: int| 0 <= k < full.len() implies row_of_cell(full[k], full_cells[k], p) by {
        if k >= n {
            assert(full[k] == tail_rows[k - n]);
            assert(full_cells[k] == tail[k - n]);
        } else {
            assert(full_cells[k] == head[k]);
        }
    }
    assert forall|k: int| 0 <= k < full.len() implies row_ok(db, p, #[trigger] full[k]) by {
        if k >= n {
            let c = tail[k - n];
            assert(full_cells[k] == c);
            assert(full_cells.contains(c));
            lemma_cell_sound(db, p, g, c);
            assert(c.nciks >= 2);
            lemma_cell_row_ok(db, p, c);
            assert(full[k] == tail_rows[k - n]);
        }
    }
    assert forall|i: int, j: int| 0 <= i < j < full.len() implies
        !same_group(#[trigger] full[i], #[trigger] full[j]) && !row_lt(full[j], full[i]) by {
        assert(!same_cell_group(full_cells[i], full_cells[j]));
        assert(full_cells[i].cv_t@ >= full_cells[j].cv_t@);
    }
    assert forall|gs: Option<int>, gt: Option<Seq<u8>>, gst: Option<Seq<u8>>|
        #[trigger] group_count(db, p, gs, gt, gst) > 0 && having(db, p, gs, gt, gst) implies
        exists|i: int| 0 <= i < full.len() && (#[trigger] full[i]).sic == gs && full[i].tlabel == gt && full[i].stmt == gst by {
        lemma_count_as_group_sum(db, p, gs, gt, gst);
        if gst != Some(p.p3) {
            lemma_group_outside(db, p, gs, gt, gst, |t: Tuple| 1int);
        }
        if !(gs is Some && p.p1 <= gs->0 <= p.p2) {
            lemma_group_outside(db, p, gs, gt, gst, |t: Tuple| 1int);
        }
        let sc = gs->0;
        if cell_at(g, p.p4, p.p3, sc, gt) is None {
            lemma_cell_absent(db, p, g, sc, gt);
        }
        let c = cell_at(g, p.p4, p.p3, sc, gt)->0;
        lemma_cell_sound(db, p, g, c);
        assert(having(db, p, gs, gt, Some(p.p3)) == (distinct_count(comp_seq(db, p, sc, gt)) >= 2));
        assert(c.nciks >= 2);
        assert(qualifies(c, p));
        assert(full_cells.contains(c));
        let k = choose|k: int| 0 <= k < full_cells.len() && full_cells[k] == c;
        assert(full[k].sic == gs && full[k].tlabel == gt && full[k].stmt == gst);
    }
    assert(full_result(db, p, full));
    assert(limited == limit_rows(full, 500));
}


/// The answer to a wide range from the ranked cells; None leaves the read to the groups of the range.
pub fn answer_ranked(groups: &Index<Index<Cell>>, ranked: &Index<Index<Cell>>, p1: i64, p2: i64, p3: &[u8], p4: &[u8], c: &Consts, Ghost(db): Ghost<Db>)
    -> (r: Option<Vec<Out>>)
    requires
        rep(*groups, tot_db(db)),
        rank_rep(*groups, *ranked),
        consts_ok(*c),
    ensures
        r matches Some(out) ==> query_result(db, params(p1 as int, p2 as int, p3@, p4@), out_view(out@)),
        r matches Some(out) ==> forall|i: int| 0 <= i < out.len() ==> out_fits(#[trigger] out_view(out@)[i]),
{
    let ghost p = params(p1 as int, p2 as int, p3@, p4@);
    let ghost g = *groups;
    let ok = make_key2(p4, p3);
    let ri_arc = match ranked.get(&ok) { Some(a) => a, None => return None };
    let ri: &Index<Cell> = &*ri_arc;
    proof { lemma_class_entries(g, *ranked, tot_db(db), p4@, p3@, *ri); }
    let cs = match walk_ranked(ri, p1, p2, Ghost(p)) { Some(v) => v, None => return None };
    let ghost es = ri.entries();
    let ghost m = choose|m: int| walk_post(es, cs@, m, p);
    proof {
        assert(walk_post(es, cs@, m, p));
        lemma_top_cells(g, *ranked, tot_db(db), *ri, p, m);
        lemma_qual_split(es, m, p);
        assert(cell_seq(cs@) == qual_cells(es.take(m), p));
        assert forall|j: int| 0 <= j < cs.len() implies {
            &&& qualifies(*cs[j], p)
            &&& cell_at(g, p.p4, p.p3, cs[j].sic as int, opt_bytes(cs[j].tlabel)) == Some(*cs[j])
            &&& cell_derived(*cs[j])
        } by {
            let full_cells = qual_cells(es, p);
            assert(cell_seq(cs@)[j] == *cs[j]);
            assert(full_cells[j] == *cs[j]);
            assert(full_cells.contains(*cs[j]));
        }
    }
    let mut cands: Vec<Cand> = Vec::with_capacity(cs.len());
    let mut i: usize = 0;
    while i < cs.len()
        invariant
            i <= cs.len(),
            cands.len() == i,
            rep(g, tot_db(db)),
            p.p3 == p3@ && p.p4 == p4@,
            forall|j: int| 0 <= j < cs.len() ==> {
                &&& qualifies(*cs[j], p)
                &&& cell_at(g, p.p4, p.p3, cs[j].sic as int, opt_bytes(cs[j].tlabel)) == Some(*cs[j])
                &&& cell_derived(*cs[j])
            },
            forall|j: int| 0 <= j < i ==> cand_sound(db, p, #[trigger] cands[j]) && !cands[j].avg_done
                && cands[j].sic == Some(cs[j].sic) && opt_bytes(cands[j].tlabel) == opt_bytes(cs[j].tlabel)
                && cands[j].cv_t@ == cs[j].cv_t@,
        decreases cs.len() - i,
    {
        let cell = &*cs[i];
        proof {
            lemma_cell_sound(db, p, g, *cell);
            assert(cell.count@ >= 2);
            lemma_exists_quot(cell.sum@, cell.count@);
        }
        let ghost q = choose|q: int| quot_ok(cell.sum@, cell.count@, q);
        let k = Cand {
            sic: Some(cell.sic),
            tlabel: match &cell.tlabel { Some(b) => Some(crate::rows::copy_bytes(b.as_slice())), None => None },
            nciks: cell.nciks,
            count: cell.count.dup(), sum: cell.sum.dup(), abs: cell.abs.dup(),
            cv_t: cell.cv_t.dup(), bits_t: cell.bits_t,
            avg_done: false, cv_a: Wide::zero(), bits_a: None, q: Ghost(q),
        };
        proof { assert(cand_sound(db, p, k)); }
        cands.push(k);
        i += 1;
    }
    let n = cands.len();
    let ghost orig = cands@;
    let mut r: usize = 0;
    while r < n
        invariant
            r <= n, n == cands.len(), n == orig.len(),
            consts_ok(*c),
            forall|j: int| 0 <= j < n ==> cand_sound(db, p, #[trigger] cands[j]) && same_key(cands[j], orig[j]),
            forall|j: int| 0 <= j < r ==> cands[j].avg_done,
            forall|j: int| r <= j < n ==> cands[j] == orig[j] && !cands[j].avg_done,
        decreases n - r,
    {
        let done = complete_avg(&cands[r], c, Ghost(db), Ghost(p));
        cands.set(r, done);
        r += 1;
    }
    let mut indices: Vec<usize> = Vec::with_capacity(n);
    let mut x: usize = 0;
    while x < n
        invariant x <= n, indices.len() == x, forall|j: int| 0 <= j < x ==> (#[trigger] indices@[j]) as int == j,
        decreases n - x,
    {
        indices.push(x);
        x += 1;
    }
    let ghost limited = cands@.map_values(|k: Cand| cand_row(p, k));
    proof {
        assert forall|j: int| 0 <= j < n implies cand_sane(#[trigger] cands[j]) && row_ok(db, p, limited[j]) by {
            lemma_cand_sane(db, p, cands[j]);
            lemma_cand_ok(db, p, cands[j]);
        }
        assert forall|j: int| 0 <= j < n implies row_of_cell(#[trigger] limited[j], qual_cells(es.take(m), p)[j], p) by {
            assert(cell_seq(cs@)[j] == *cs[j]);
            assert(same_key(cands[j], orig[j]));
        }
        lemma_top_answer(db, p, g, *ranked, *ri, m, limited);
    }
    emit_limited(&cands, &indices, n, p3, Ghost(db), Ghost(p), Ghost(limited))
}

}
