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

    async def test_quick_and_history(self):
        from storage import save_prices
        shops=[dict(store_id=i,store=str(i),distance_m=i,status="营业中",
                    pickup_access="明确限制" if i==1 else "未发现取餐限制") for i in range(1,9)]
        product=dict(productId=7,skuCode="ICE",productName="美式")
        save_prices([dict(store_id=8,store="8",product="美式",sku="ICE",estimate_yuan=8)],"checkout")
        async def discover(*args):
            return [s.copy() for s in shops],{}
        with patch("targets.discover",discover), patch("targets.match_drink",AsyncMock(return_value=product)), patch("targets.preview_sku",AsyncMock(return_value={"checkout":{"discountPrice":9.9}})):
            fast=await targets.search_page(None,None,None,0,mode="nearest")
            self.assertIsNone(fast["next_offset"])
            self.assertEqual(fast["nearest_verified_hit"]["store_id"],2)
            self.assertEqual(fast["summary"]["checked"],6)
            history=await targets.search_page(None,None,None,0,mode="history")
            first=history["stores"][0]
            self.assertEqual((first["store_id"],first["historical_low_yuan"],first["checkout_yuan"]),(8,8,9.9))
            self.assertEqual(history["next_offset"],6)

    def test_switch_rule_and_map(self):
        from luckin import navigation
        from urllib.parse import urlsplit,parse_qs
        link=navigation(dict(longitude=113,latitude=22,deptName="A&B",address="大堂"))
        self.assertEqual(parse_qs(urlsplit(link["map_url"]).query)["name"],["A&B"])
        set_comparison_policy(500,2)
        base=dict(store_id=1,checkout_yuan=12.45,pickup_access="未发现取餐限制",distance_m=0)
        rows=[base,dict(base,store_id=2,checkout_yuan=6,distance_m=2000),
              dict(base,store_id=3,checkout_yuan=10.45,distance_m=300)]
        advice=targets.switch_advice(rows,1)
        self.assertEqual((advice["decision"],advice["candidate"]["store_id"],advice["saved_yuan"]),("可换店",3,2))

    async def test_retry_and_history_groups(self):
        shops = [dict(store_id=i, store=str(i), distance_m=i, status="营业中",
                      pickup_access="未发现取餐限制") for i in range(1,7)]
        shops[2]["pickup_access"] = "明确限制"
        shops[3]["pickup_access"] = "通行待确认"
        shops[4]["status"] = "打烊中"
        product = dict(productId=7,skuCode="ICE",productName="美式")
        attempts = {}
        async def match(sid, *args):
            attempts[sid] = attempts.get(sid,0)+1
            if sid == 2 and attempts[sid] == 1:
                raise targets.MatchError("没有找到这款饮品")
            if sid == 6:
                return dict(product,skuCode="OTHER")
            return product
        async def preview(sid,*args):
            return dict(checkout=dict(discountPrice=9.9 if sid==2 else 12.45))
        with patch("targets.discover",AsyncMock(return_value=(shops,{}))), patch("targets.match_drink",match), patch("targets.preview_sku",preview):
            page = await targets.search_page(None,None,None,0,mode="nearest")
            self.assertEqual(page["nearest_verified_hit"]["store_id"],2)
            again = await targets.search_page(None,None,page["scan_id"],0)
            self.assertEqual(page["stores"],again["stores"])
        self.assertEqual(attempts,{1:2,2:2,6:2})
        summary = targets.get_check_history()[0]
        self.assertEqual((summary["checked"],summary["quoted"],summary["hits"]),(6,2,1))
        self.assertEqual([r["retry"]["outcome"] for r in summary["retries"]],["补查成功","仍未核价"])
        self.assertEqual({k:[r["store_id"] for r in v] for k,v in summary["store_groups"].items()},
                         {"取餐受限":[3],"通行待确认":[4],"已打烊或暂停营业":[5],"其余未核价":[6]})
        self.assertEqual(targets.collect_target_alerts(page["scan_id"])[0]["store_id"],2)
