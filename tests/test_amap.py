from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from amap import RoutePoint, route_details, walking_route


class WalkingTests(IsolatedAsyncioTestCase):
    def test_steps_and_minutes(self):
        path = dict(distance="281", duration="231",steps=[dict(instruction="沿金融街向东步行")])
        self.assertEqual(route_details({"route":{"paths":[path]}}),
                         dict(walking_m=281,minutes=4,steps=["沿金融街向东步行"]))
        with self.assertRaises(ValueError):
            route_details({"paths":[]})

    async def test_link_without_key(self):
        a=RoutePoint(name="起点",longitude=113.898512,latitude=22.527789)
        b=RoutePoint(name="终点",longitude=113.898336,latitude=22.529249)
        with patch.dict("os.environ",AMAP_MAPS_API_KEY=""):
            r=await walking_route(a,b)
        self.assertIn("mode=walk",r["navigation_url"])
        self.assertNotIn("walking_m",r)
