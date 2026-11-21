// A read of a wide range: walk the ranked cells of the class from the largest total and stop when
// five hundred groups of the range with at least two companies are in.
use vstd::prelude::*;
use std::sync::Arc;
use verus_prooflib::ordered::{Index, Key, KeyView, key_lt, ordered_rows, lemma_key_order};
use crate::cells::*;
use crate::gen_spec::Params;
use crate::ranked::*;
use crate::keys::*;
use crate::rec::opt_bytes;

verus! {

/// The most groups a read of the answer keeps.
pub const ANSWER_ROWS: usize = 500;

/// A range this wide of sics is read from the ranked cells first.
pub const WIDE_SICS: i128 = 200;

/// The most ranked cells a walk looks at before the read goes to the groups of the range instead.
pub const WALK_BUDGET: usize = 20000;

pub open spec fn qualifies(c: Cell, p: Params) -> bool {
    p.p1 <= c.sic as int <= p.p2 && c.nciks >= 2
}

pub open spec fn in_sics(c: Cell, p: Params) -> bool {
    p.p1 <= c.sic as int <= p.p2
}

/// The cells of the entries that count for the answer, in order.
pub open spec fn qual_cells(es: Seq<(KeyView, Cell)>, p: Params) -> Seq<Cell>
    decreases es.len(),
{
    if es.len() == 0 { Seq::empty() }
    else if qualifies(es.last().1, p) { qual_cells(es.drop_last(), p).push(es.last().1) }
    else { qual_cells(es.drop_last(), p) }
}

pub proof fn lemma_qual_split(es: Seq<(KeyView, Cell)>, m: int, p: Params)
    requires 0 <= m <= es.len(),
    ensures qual_cells(es, p) == qual_cells(es.take(m), p) + qual_cells(es.skip(m), p),
    decreases es.len() - m,
{
    if m < es.len() {
        let last = es.last();
        assert(es.take(m) + es.skip(m) =~= es);
        lemma_qual_split(es.drop_last(), m, p);
        assert(es.drop_last().take(m) =~= es.take(m));
        assert(es.drop_last().skip(m) =~= es.skip(m).drop_last());
        assert(es.skip(m).last() == last);
        if qualifies(last.1, p) {
            assert(qual_cells(es.skip(m), p) == qual_cells(es.skip(m).drop_last(), p).push(last.1));
            assert(qual_cells(es, p) =~= qual_cells(es.take(m), p) + qual_cells(es.skip(m), p));
        } else {
            assert(qual_cells(es, p) =~= qual_cells(es.take(m), p) + qual_cells(es.skip(m), p));
        }
    } else {
        assert(es.skip(m) =~= Seq::<(KeyView, Cell)>::empty());
        assert(es.take(m) =~= es);
    }
}

pub open spec fn cell_seq(v: Seq<Arc<Cell>>) -> Seq<Cell> {
    v.map_values(|a: Arc<Cell>| *a)
}

/// What a finished walk leaves: the cells counted from the entries before m, the rest of the entries after them.
pub open spec fn walk_post(es: Seq<(KeyView, Cell)>, cs: Seq<Arc<Cell>>, m: int, p: Params) -> bool {
    &&& 0 <= m <= es.len()
    &&& cell_seq(cs) == qual_cells(es.take(m), p)
    &&& cs.len() <= ANSWER_ROWS
    &&& (m == es.len() || cs.len() == ANSWER_ROWS)
    &&& forall|i: int| 0 <= i < m && in_sics(#[trigger] es[i].1, p) ==> cell_rank(es[i].1) > i64::MIN
    &&& (m == es.len() || (m > 0 && cell_rank(es[m - 1].1) > i64::MIN
        && forall|j: int| m <= j < es.len() ==> cell_rank(#[trigger] es[j].1) >= cell_rank(es[m - 1].1)))
}

pub open spec fn walk_done(es: Seq<(KeyView, Cell)>, cs: Seq<Arc<Cell>>, p: Params) -> bool {
    exists|m: int| #[trigger] walk_post(es, cs, m, p)
}

/// The ranked cells of a class from the first to the ones that make the answer: the groups of the range with at
/// least two companies, cut at the first five hundred.  None when the walk meets a cell in the range that is
/// not ranked by its total, or looks at too many.
pub fn walk_ranked(ri: &Index<Cell>, p1: i64, p2: i64, Ghost(p): Ghost<Params>) -> (res: Option<Vec<Arc<Cell>>>)
    requires
        ri.wf(),
        p.p1 == p1 as int,
        p.p2 == p2 as int,
        forall|i: int| 0 <= i < ri.entries().len() ==> (#[trigger] ri.entries()[i]).0 == rkey(ri.entries()[i].1),
        forall|i: int| 0 <= i < ri.entries().len() ==> cell_derived((#[trigger] ri.entries()[i]).1),
    ensures
        res matches Some(cs) ==> walk_done(ri.entries(), cs@, p),
{
    let ghost es = ri.entries();
    proof { ri.model(); }
    let mut cur = ri.cursor();
    let mut got: Vec<Arc<Cell>> = Vec::new();
    let mut visits: usize = 0;
    let ghost mut i: int = 0;
    proof { assert(es.take(0) =~= Seq::<(KeyView, Cell)>::empty()); assert(es.skip(0) =~= es); }
    loop
        invariant
            ordered_rows(es),
            es == ri.entries(),
            0 <= i <= es.len(),
            cur.remaining() == es.skip(i),
            cur.work() >= 0,
            cell_seq(got@) == qual_cells(es.take(i), p),
            got.len() <= ANSWER_ROWS,
            visits == i,
            p.p1 == p1 as int,
            p.p2 == p2 as int,
            forall|j: int| 0 <= j < es.len() ==> (#[trigger] es[j]).0 == rkey(es[j].1),
            forall|j: int| 0 <= j < es.len() ==> cell_derived((#[trigger] es[j]).1),
            forall|j: int| 0 <= j < i && in_sics(#[trigger] es[j].1, p) ==> cell_rank(es[j].1) > i64::MIN,
            got.len() < ANSWER_ROWS,
        decreases cur.work(),
    {
        let ghost rem0 = cur.remaining();
        let next = cur.next();
        match next {
            None => {
                proof {
                    assert(es.skip(i).len() == 0);
                    assert(i == es.len());
                    assert(es.take(i) =~= es);
                    assert(walk_post(ri.entries(), got@, i, p));
                    assert(walk_done(ri.entries(), got@, p));
                }
                return Some(got);
            },
            Some(row) => {
                proof {
                    assert(rem0[0] == (row.0.view(), *row.1));
                    assert(rem0[0] == es[i]);
                    assert(cur.remaining() == es.skip(i + 1));
                    assert(es.take(i + 1).drop_last() =~= es.take(i));
                    assert(es.take(i + 1).last() == es[i]);
                }
                let cell = &*row.1;
                let inside = cell.sic >= p1 && cell.sic <= p2;
                if visits >= WALK_BUDGET {
                    return None;
                }
                visits += 1;
                if inside {
                    proof {
                        assert(in_sics(es[i].1, p));
                    }
                    if cell.rank == i64::MIN {
                        return None;
                    }
                    proof { assert(cell_rank(es[i].1) > i64::MIN); }
                    if cell.nciks >= 2 {
                        got.push(row.1.clone());
                        proof {
                            assert(qualifies(es[i].1, p));
                            assert(cell_seq(got@) =~= cell_seq(got@.drop_last()).push(*row.1));
                        }
                    } else {
                        proof { assert(!qualifies(es[i].1, p)); }
                    }
                } else {
                    proof { assert(!in_sics(es[i].1, p)); assert(!qualifies(es[i].1, p)); }
                }
                proof {
                    assert forall|j: int| 0 <= j < i + 1 && in_sics(#[trigger] es[j].1, p) implies cell_rank(es[j].1) > i64::MIN by {
                        if j == i { assert(in_sics(es[i].1, p)); }
                    }
                    i = i + 1;
                }
                if got.len() == ANSWER_ROWS {
                    proof {
                        let m = i;
                        assert(cell_seq(got@) == qual_cells(es.take(m), p));
                        assert(m > 0);
                        assert forall|j: int| m <= j < es.len() implies cell_rank(#[trigger] es[j].1) >= cell_rank(es[m - 1].1) by {
                            assert(key_lt(es[m - 1].0, es[j].0));
                        }
                        assert(walk_post(ri.entries(), got@, m, p));
                        assert(walk_done(ri.entries(), got@, p));
                    }
                    return Some(got);
                }
            },
        }
    }
}


/// The cells counted are exactly those of the entries that qualify.
pub proof fn lemma_qual_mem(es: Seq<(KeyView, Cell)>, p: Params)
    ensures
        forall|c: Cell| #[trigger] qual_cells(es, p).contains(c) <==>
            (exists|i: int| 0 <= i < es.len() && es[i].1 == c && qualifies(c, p)),
    decreases es.len(),
{
    broadcast use vstd::seq_lib::group_seq_properties;
    if es.len() > 0 {
        lemma_qual_mem(es.drop_last(), p);
        let last = es.last();
        assert forall|c: Cell| #[trigger] qual_cells(es, p).contains(c) <==>
            (exists|i: int| 0 <= i < es.len() && es[i].1 == c && qualifies(c, p)) by {
            if qualifies(last.1, p) {
                assert(qual_cells(es, p) == qual_cells(es.drop_last(), p).push(last.1));
                assert(qual_cells(es, p).contains(last.1));
            } else {
                assert(qual_cells(es, p) == qual_cells(es.drop_last(), p));
            }
            if qual_cells(es, p).contains(c) {
                if qualifies(last.1, p) && c == last.1 {
                    assert(es[es.len() - 1].1 == c);
                } else {
                    assert(qual_cells(es.drop_last(), p).contains(c));
                    let i = choose|i: int| 0 <= i < es.drop_last().len() && es.drop_last()[i].1 == c && qualifies(c, p);
                    assert(es[i] == es.drop_last()[i]);
                }
            }
            if exists|i: int| 0 <= i < es.len() && es[i].1 == c && qualifies(c, p) {
                let i = choose|i: int| 0 <= i < es.len() && es[i].1 == c && qualifies(c, p);
                if i == es.len() - 1 {
                    assert(es[i] == last);
                } else {
                    assert(es.drop_last()[i] == es[i]);
                }
            }
        }
    }
}

/// The counted cells are in the order of their entries.
pub proof fn lemma_qual_ranks(es: Seq<(KeyView, Cell)>, p: Params)
    requires
        ordered_rows(es),
        forall|j: int| 0 <= j < es.len() ==> (#[trigger] es[j]).0 == rkey(es[j].1),
    ensures
        forall|a: int, b: int| 0 <= a < b < qual_cells(es, p).len() ==> cell_rank(qual_cells(es, p)[a]) <= cell_rank(qual_cells(es, p)[b]),
    decreases es.len(),
{
    if es.len() > 0 {
        let es1 = es.drop_last();
        assert(ordered_rows(es1));
        lemma_qual_ranks(es1, p);
        lemma_qual_mem(es1, p);
        let q1 = qual_cells(es1, p);
        let last = es.last();
        if qualifies(last.1, p) {
            let q = q1.push(last.1);
            assert(qual_cells(es, p) == q);
            assert forall|a: int, b: int| 0 <= a < b < q.len() implies cell_rank(q[a]) <= cell_rank(q[b]) by {
                if b == q.len() - 1 {
                    assert(q1.contains(q[a]));
                    let i = choose|i: int| 0 <= i < es1.len() && es1[i].1 == q[a] && qualifies(q[a], p);
                    assert(es[i] == es1[i]);
                    assert(key_lt(es[i].0, last.0));
                }
            }
        }
    }
}


pub open spec fn same_cell_group(a: Cell, b: Cell) -> bool {
    a.sic == b.sic && opt_bytes(a.tlabel) == opt_bytes(b.tlabel)
}

pub open spec fn groups_distinct(es: Seq<(KeyView, Cell)>) -> bool {
    forall|i: int, j: int| 0 <= i < j < es.len() ==> !same_cell_group((#[trigger] es[i]).1, (#[trigger] es[j]).1)
}

/// The counted cells are of distinct groups when the entries are.
pub proof fn lemma_qual_distinct(es: Seq<(KeyView, Cell)>, p: Params)
    requires groups_distinct(es),
    ensures forall|a: int, b: int| 0 <= a < b < qual_cells(es, p).len() ==> !same_cell_group(qual_cells(es, p)[a], qual_cells(es, p)[b]),
    decreases es.len(),
{
    if es.len() > 0 {
        let es1 = es.drop_last();
        assert(groups_distinct(es1)) by {
            assert forall|i: int, j: int| 0 <= i < j < es1.len() implies !same_cell_group((#[trigger] es1[i]).1, (#[trigger] es1[j]).1) by {
                assert(es1[i] == es[i] && es1[j] == es[j]);
            }
        }
        lemma_qual_distinct(es1, p);
        lemma_qual_mem(es1, p);
        let q1 = qual_cells(es1, p);
        let last = es.last();
        if qualifies(last.1, p) {
            let q = q1.push(last.1);
            assert(qual_cells(es, p) == q);
            assert forall|a: int, b: int| 0 <= a < b < q.len() implies !same_cell_group(q[a], q[b]) by {
                if b == q.len() - 1 {
                    assert(q1.contains(q[a]));
                    let i = choose|i: int| 0 <= i < es1.len() && es1[i].1 == q[a] && qualifies(q[a], p);
                    assert(es[i] == es1[i]);
                    assert(!same_cell_group(es[i].1, es[es.len() - 1].1));
                }
            }
        }
    }
}

/// The entries of a class's ranked index: each is the stored cell of its group, under its own key.
pub proof fn lemma_class_entries(g: Index<Index<Cell>>, r: Index<Index<Cell>>, tot: Tot, u: Seq<u8>, st: Seq<u8>, ri: Index<Cell>)
    requires
        rep(g, tot),
        rank_rep(g, r),
        r.at(key2(u, st)) == Some(ri),
    ensures
        ri.wf(),
        ordered_rows(ri.entries()),
        forall|i: int| 0 <= i < ri.entries().len() ==> (#[trigger] ri.entries()[i]).0 == rkey(ri.entries()[i].1),
        forall|i: int| 0 <= i < ri.entries().len() ==> cell_at(g, u, st, (#[trigger] ri.entries()[i]).1.sic as int, opt_bytes(ri.entries()[i].1.tlabel)) == Some(ri.entries()[i].1),
        forall|i: int| 0 <= i < ri.entries().len() ==> cell_derived((#[trigger] ri.entries()[i]).1),
        groups_distinct(ri.entries()),
{
    reveal(rank_rep);
    let es = ri.entries();
    ri.map_model();
    assert(ri.wf());
    assert forall|i: int| 0 <= i < es.len() implies ri.at((#[trigger] es[i]).0) == Some(es[i].1) by {
        assert(es.contains(es[i]));
    }
    assert forall|i: int| 0 <= i < es.len() implies (#[trigger] es[i]).0 == rkey(es[i].1)
        && cell_at(g, u, st, es[i].1.sic as int, opt_bytes(es[i].1.tlabel)) == Some(es[i].1) by {
        assert(rank_at(r, u, st, es[i].0) == Some(es[i].1));
    }
    assert forall|i: int| 0 <= i < es.len() implies cell_derived((#[trigger] es[i]).1) by {
        lemma_cell_derived(g, tot, u, st, es[i].1);
    }
    assert forall|i: int, j: int| 0 <= i < j < es.len() implies !same_cell_group((#[trigger] es[i]).1, (#[trigger] es[j]).1) by {
        if same_cell_group(es[i].1, es[j].1) {
            assert(cell_at(g, u, st, es[i].1.sic as int, opt_bytes(es[i].1.tlabel)) == Some(es[i].1));
            assert(cell_at(g, u, st, es[j].1.sic as int, opt_bytes(es[j].1.tlabel)) == Some(es[j].1));
            assert(es[i].1 == es[j].1);
            assert(key_lt(es[i].0, es[j].0));
            lemma_key_order(es[i].0, es[i].0);
        }
    }
}

}
