import unittest
from eggithub.core import GitHub,GuardError
from eggithub.graphql import repository_identity
from tests.test_durable import REPO,CFG,Fake
class GraphQLTests(unittest.TestCase):
    def test_identity(self):
        fake=Fake()
        fake.responses=[(200,{"data":{"repository":{"databaseId":7,"nameWithOwner":REPO,"isPrivate":False,"defaultBranchRef":{"name":"main"}},"rateLimit":{"remaining":10}}})]
        api=GitHub("test",CFG,fake)
        self.assertEqual(repository_identity(api,REPO)["repository_id"],7)
        self.assertEqual(fake.calls[0][1],"/graphql")
        self.assertIn("query RepoIdentity",fake.calls[0][2]["query"])
    def test_error_and_isolation(self):
        fake=Fake()
        api=GitHub("test",CFG,fake)
        with self.assertRaises(GuardError):repository_identity(api,"owner/other")
        self.assertEqual(fake.calls,[])
        fake.responses=[(200,{"errors":[{"message":"secret"}]})]
        with self.assertRaises(GuardError):repository_identity(api,REPO)
