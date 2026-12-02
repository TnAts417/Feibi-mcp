import os
import tempfile
import unittest
from unittest.mock import patch

import server
from storage import Store


class CoffeeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, COFFEE_DATA_DIR=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        mock = patch("pricing.upstream", side_effect=self.remote)
        self.api = mock.start()
        self.addCleanup(mock.stop)
        self.store = Store(deptId=1, deptName="原店", latitude=22, longitude=113)
        server.set_preferences("美式", default_store=self.store, options={"温度": "冰"})

    async def remote(self, name, args):
        if name == "queryShopList":
            data = [dict(deptId=2, deptName="其他店", distance=0.2)]
        elif name == "searchProductForMcp":
            hot = "热" in args["query"]
            data = [dict(productName="美式", productId=7, skuCode="HOT" if hot else "ICE",
                         productAttrs=[dict(attributeId=1, attributeName="温度", productSubAttrs=[
                             dict(attributeId=2 if hot else 3, attributeName="热" if hot else "冰")])],
                         estimatePrice=10 if args["deptId"] == 1 else None)]
        elif name == "previewOrder":
            data = dict(discountPrice=9)
        else:
            self.fail(name)
        return dict(code=0, data=data)

    async def test_compare_and_override(self):
        hot, missing = await server.find_cheapest_coffee(temporary_options={"温度": "热"})
        self.assertEqual((hot["store_id"], hot["sku"], hot["quoted_stores"]), (1, "HOT", 1))
        self.assertEqual(missing["reason"], "缺少有效预估价")
        cold, _ = await server.find_cheapest_coffee(price_type="estimate")
        self.assertEqual(cold["sku"], "ICE")

    async def test_preview(self):
        result = await server.preview_coffee()
        self.assertEqual(result["checkout"]["discountPrice"], 9)
        self.api.assert_awaited_with("previewOrder", dict(deptId=1, productList=[
            dict(amount=1, productId=7, skuCode="ICE")]))

    async def test_cheapest_preview_tie(self):
        async def tie(name, args):
            reply = await self.remote(name, args)
            if name == "searchProductForMcp":
                reply["data"][0]["estimatePrice"] = 10
            return reply
        self.api.side_effect = tie
        result = await server.preview_cheapest_coffee()
        self.assertEqual((result["selected_store"], result["estimate_yuan"], result["checkout_yuan"]),
                         ("原店", 10, 9))
        self.api.assert_awaited_with("previewOrder", dict(deptId=1, productList=[
            dict(amount=1, productId=7, skuCode="ICE")]))

    async def test_history_separates_sources_and_skus(self):
        await server.preview_cheapest_coffee()
        await server.find_cheapest_coffee(temporary_options={"温度": "热"})
        history = server.get_price_history(store_id=1, sku="ICE")
        self.assertEqual({(s["kind"], s["minimum_yuan"], s["samples"]) for s in history["summaries"]},
                         {("estimate", 10, 1), ("checkout", 9, 1)})
        self.assertEqual(server.get_price_history(store_id=2)["observations"], [])

    async def test_locations_filters_and_checkout_policy(self):
        server.save_place("公司", self.store)
        server.set_comparison_policy(500, 2)
        async def checkout(name, args):
            reply = await self.remote(name, args)
            if name == "queryShopList":
                reply["data"] = [
                    dict(deptId=1, deptName="原店", distance=0, workStatus="营业中"),
                    dict(deptId=3, deptName="停业", distance=0.1, workStatus="休息中"),
                    dict(deptId=2, deptName="其他店", distance=0.2, workStatus="营业中"),
                    dict(deptId=4, deptName="远店", distance=0.6, workStatus="营业中")]
            if name == "previewOrder":
                reply["data"]["discountPrice"] = 10 if args["deptId"] == 1 else 9
            return reply
        self.api.side_effect = checkout
        rows = await server.find_cheapest_coffee(place="公司", open_only=True, price_type="checkout")
        self.assertEqual([r["store_id"] for r in rows], [2, 1])
        self.assertTrue(rows[1]["recommended"])
        self.assertEqual(rows[1]["quoted_stores"], 2)

    async def test_history_uses_prior_days_only(self):
        from storage import database
        from datetime import datetime, timedelta, timezone
        yesterday = datetime.now(timezone(timedelta(hours=8))) - timedelta(days=1)
        with database() as db:
            for sku, kind, cents in [("ICE", "estimate", 1200), ("ICE","checkout", 500), ("HOT","estimate", 400)]:
                db.execute("INSERT INTO price_history VALUES (?,?,?,?,?,?,?)",
                           (yesterday.isoformat(), 1, "原店", "美式", sku, kind, cents))
        result = await server.compare_price_history()
        self.assertEqual((result["observed_days"],result["difference_yuan"]), (1,-2))

    async def test_coupon_recheck_pins_original_item(self):
        first=await server.preview_coffee()
        async def discounted(name,args):
            self.assertEqual(args,dict(deptId=1,productList=[dict(amount=1,productId=7,skuCode="ICE")]))
            return dict(code=0,data=dict(discountPrice=8.5))
        self.api.side_effect=discounted
        after=await server.recheck_coupon(first["preview_ref"])
        self.assertEqual((after["before_yuan"],after["now_yuan"],after["saved_yuan"]),(9,8.5,.5))
        self.assertIsNone(after["coupon_name"])

    async def test_discount_comparison(self):
        import pricing
        from storage import database
        self.api.side_effect=[
            dict(code=0,data=dict(totalInitialPrice=15,privilegeMoney=2.55,discountPrice=12.45,couponName="会员券")),
            dict(code=0,data=dict(totalInitialPrice=15,privilegeMoney=5.1,discountPrice=9.9,couponCodeList=["private-code"]))]
        old=await pricing.preview_sku(1,"美式",7,"ICE")
        new=await pricing.preview_sku(1,"美式",7,"ICE")
        with database() as db:
            db.execute("UPDATE preview_refs SET observed='2020-01-01T10:00:00+00:00' WHERE ref=?",(old["preview_ref"],))
        result=await pricing.explain_discount(after_ref=new["preview_ref"])
        self.assertEqual(result["before"]["coupon_names"],["会员券"])
        self.assertEqual(result["after"]["coupon_status"],"券名未知")
        self.assertNotIn("private-code",str(result))
        self.assertEqual(result["change_yuan"],dict(original_yuan=0,discount_yuan=2.55,checkout_yuan=-2.55))
        with database() as db:
            db.execute("DELETE FROM preview_discounts WHERE ref=?",(old["preview_ref"],))
        result=await pricing.explain_discount(after_ref=new["preview_ref"])
        self.assertIsNone(result["change_yuan"]["discount_yuan"])

    async def test_daily_stops_at_origin_or_compares_checkout(self):
        from storage import set_comparison_policy
        set_comparison_policy(500,2)
        base_price = 9.9
        async def remote(name,args):
            if name=="queryShopList":
                return dict(code=0,data=[dict(deptId=i,deptName=str(i),distance=i/10,workStatus="营业中")
                                         for i in (1,2)])
            if name=="previewOrder":
                return dict(code=0,data=dict(discountPrice=base_price if args["deptId"]==1 else 9))
            return await self.remote(name,args)
        self.api.side_effect=remote
        row, = await server.find_cheapest_coffee()
        self.assertEqual(row["decision"],"原店已达目标价")
        self.assertEqual(row["checked_stores"],1)
        self.assertEqual(self.api.await_count,3)
        self.assertNotIn("walking_route", row)
        base_price=12.45
        chosen,original=await server.find_cheapest_coffee()
        self.assertEqual((chosen["store_id"],chosen["difference_yuan"],original["store_id"]),(2,-3.45,1))

        self.assertEqual(chosen["saving_yuan"], 3.45)
        self.assertIn("坐标", chosen["walking_route"]["route_status"])
        async def with_coords(name, args):
            reply = await remote(name, args)
            if name == "queryShopList":
                reply["data"][1].update(longitude=113.898336, latitude=22.529249)
            return reply
        self.api.side_effect = with_coords
        with patch("pricing.walking_route", return_value={"walking_m": 333, "minutes": 5}) as walk:
            chosen, _ = await server.find_cheapest_coffee()
        origin, destination = walk.await_args.args
        self.assertEqual((origin.longitude, destination.longitude), (113, 113.898336))
        self.assertEqual(chosen["walking_route"], {"walking_m": 333, "minutes": 5})
