import unittest
from uuid import UUID

from ml.artist_candidates import Candidate, Identity, Policy, prepare, select_candidates
from ml.evaluate_metadata import affinity, features, fuse


class MetadataTests(unittest.TestCase):
    def test_duplicate_uuid_credit_and_missing_title(self):
        ids=[str(UUID(int=i)) for i in range(1,4)]
        seed=features({"artist_credits":[{"artist_id":i} for i in [ids[0],ids[0],ids[1]]],"title":"Ｃafé Mix"})
        other=features({"artist_credits":[{"artist_id":ids[1]}],"title":"café mix"})
        self.assertEqual(seed.artists,tuple(ids[:2]))
        self.assertEqual(affinity(seed,other),(.25,1.,.625))
        missing=features({"artist_credits":[],"title":"!!!"})
        self.assertEqual(affinity(seed,missing),(None,None,None))

    def test_canonical_exclusion_strict_credits_and_exact_fallback(self):
        identities={0:Identity("seed",("a",)),1:Identity("one",("b","a")),
                    2:Identity("two",("b",)),3:Identity("seed",("d",)),4:Identity("two",("b",))}
        edges=tuple(Candidate(i,.9-i*.1,3,i) for i in range(1,5))
        prepared=prepare(0,identities[0],edges,identities,[5]*5)
        pool=select_candidates(prepared,Policy(),.8,100,limit=100).rows
        self.assertEqual([x.edge.index for x in pool],[1,2])
        self.assertEqual(fuse(pool,[None,None],1),pool)
        self.assertEqual(fuse(pool,[.2,.2],1),pool)
        self.assertEqual(fuse(pool,[None,.9],0),pool)
        self.assertEqual(fuse(pool,[0,1],1),tuple(reversed(pool)))
        self.assertEqual([x.edge.index for x in select_candidates(prepared,Policy(True),.8,100).rows],[2])
