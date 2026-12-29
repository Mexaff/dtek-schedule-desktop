import unittest

from dtek_parser.address import (AddressError, city_notice, current_status, parse_address, pick_house,
                                 pick_one, summarize_day)


class AddressTest(unittest.TestCase):
    def test_parse_address(self):
        self.assertEqual(parse_address("Дніпро, Пчілки Олени, 5"), ("Дніпро", "Пчілки Олени", "5"))
        with self.assertRaises(AddressError):
            parse_address("Дніпро 71")

    def test_pick_one(self):
        streets = ["вул. Пчілки", "вул. Пчілки Івана", "вул. Пчілки Олени", "пл. Героїв", "вул. Героїв"]
        self.assertEqual(pick_one("Пчілки Олени", streets, "Вулиця"), "вул. Пчілки Олени")
        self.assertEqual(pick_one("вулиця пчілки олени", streets, "Вулиця"), "вул. Пчілки Олени")
        self.assertEqual(pick_one("Пчілки", streets, "Вулиця"), "вул. Пчілки")
        self.assertEqual(pick_one("Олени", streets, "Вулиця"), "вул. Пчілки Олени")
        self.assertEqual(pick_one("пл. Героїв", streets, "Вулиця"), "пл. Героїв")
        with self.assertRaisesRegex(AddressError, "неоднозначна"):
            pick_one("Героїв", streets, "Вулиця")
        with self.assertRaisesRegex(AddressError, "не знайдено"):
            pick_one("Шевченка", streets, "Вулиця")
        self.assertEqual(pick_one("Дніпро", ["м. Дніпро", "с. Дніпровське"], "Місто"), "м. Дніпро")

    def test_pick_house(self):
        self.assertEqual(pick_house("71", ["69", "71", "71А"]), "71")
        self.assertEqual(pick_house("71а", ["69", "71", "71А"]), "71А")
        with self.assertRaisesRegex(AddressError, "схожі: 71, 71А"):
            pick_house("71Б", ["71", "71А", "7"])

    def test_summarize_day(self):
        slots = {str(k): "yes" for k in range(1, 25)}
        slots.update({"5": "no", "6": "no", "7": "first", "11": "second", "12": "no", "20": "maybe", "24": "no"})
        self.assertEqual(summarize_day(slots), {
            "off": ["04:00-06:30", "10:30-12:00", "23:00-24:00"], "maybe": ["19:00-20:00"], "unknown": False})
        self.assertTrue(summarize_day({})["unknown"])

    def test_status(self):
        self.assertFalse(current_status({"sub_type": "", "start_date": "", "end_date": "", "type": ""})["outage"])
        planned = current_status({"type": "1", "sub_type": "x", "start_date": "a", "end_date": "b"})
        self.assertEqual(planned["reason"], "планові ремонтні роботи")
        emergency = {"type": "2", "sub_type": "Екстренні відключення (Аварійне без застосування графіку погодинних відключень)",
                     "start_date": "10:33 27.11.2026", "end_date": "00:00 28.11.2026"}
        self.assertTrue(current_status(emergency)["emergency"])
        self.assertTrue(city_notice(emergency)["emergency"])
        self.assertIsNone(city_notice({"sub_type": "", "start_date": "", "end_date": ""}))


if __name__ == "__main__":
    unittest.main()
