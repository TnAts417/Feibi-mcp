import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

import targets
from storage import Store, comparison_policy, set_comparison_policy, set_preferences


class TargetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, COFFEE_DATA_DIR=directory.name)
        env.start()
        self.addCleanup(env.stop)
        self.origin = Store(deptId=1, deptName="原店", latitude=22, longitude=113)
        set_preferences("美式", default_store=self.origin, options={"温度":"冰"})

    async def test_discover_deduplicates_and_clips_to_origin(self):
        near = dict(deptId=2, deptName="附近", latitude=22.001, longitude=113)
        far = dict(near, deptId=3, latitude=23)
        mock = AsyncMock(return_value=dict(code=0,data=[near,far]))
        with patch("targets.upstream",mock), patch("targets.asyncio.sleep",new_callable=AsyncMock):
            shops,coverage = await targets.discover(self.origin,5000)
        self.assertEqual([r["store_id"] for r in shops],[1,2])
        self.assertEqual(coverage["sample_points"],13)
        self.assertTrue(100 < shops[1]["distance_m"] < 120)

    async def test_pages_price_boundary_and_alert_dedup(self):
        set_comparison_policy(500,2)
        targets.set_target_policy(5000)
        self.assertEqual(comparison_policy(),(500,2))
        shops=[dict(store_id=i,store=str(i),distance_m=i,status="营业中",pickup_access="明确限制" if i==7 else "未发现取餐限制") for i in range(1,8)]
        product=dict(productId=1,skuCode="ICE",productName="美式")
        async def preview(sid,*args):
            return dict(checkout=dict(discountPrice=9.9 if sid==7 else 10))
        with patch("targets.discover",AsyncMock(return_value=(shops,{}))), patch("targets.match_drink",AsyncMock(return_value=product)), patch("targets.preview_sku",preview):
            page=await targets.search_page(None,None,None,0)
            self.assertFalse(page["matched"])
            last=await targets.search_page(None,None,page["scan_id"],page["next_offset"])
            self.assertIsNone(last["next_offset"])
            self.assertEqual(last["matched"][0]["store_id"],7)
            self.assertEqual(len(targets.collect_target_alerts(page["scan_id"])),1)
            self.assertEqual(targets.collect_target_alerts(page["scan_id"]),[])

            summary=targets.get_check_history()[0]
            self.assertEqual((summary["status"],summary["quoted"],summary["hits"]),("完成",7,1))
            self.assertEqual(summary["lowest"]["store_id"],7)
            self.assertEqual(summary["lowest_without_known_restriction"]["checkout_yuan"],10)

    def test_pickup_evidence(self):
        self.assertEqual(targets.pickup_access("大学校区内部店")["pickup_access"], "明确限制")
        self.assertEqual(targets.pickup_access("北校区")["pickup_access"], "通行待确认")
        self.assertIn("官方标签",targets.pickup_access("中心店",["仅限员工"])["pickup_evidence"])
