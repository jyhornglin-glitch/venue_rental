from django.core.management.base import BaseCommand
from reservations.models import Venue


INITIAL_VENUES = [
    {
        "name": "佛堂大殿",
        "capacity": 200,
        "location": "道場內（待確認樓層）",
        "description": "主要佛堂與大型共修活動場地（初始建置資料，容納人數與樓層位置可依實際狀況調整）。",
    },
    {
        "name": "視聽教室",
        "capacity": 60,
        "location": "道場內（待確認樓層）",
        "description": "視聽設備教學與課程活動場地（初始建置資料，容納人數與樓層位置可依實際狀況調整）。",
    },
    {
        "name": "合心室",
        "capacity": 30,
        "location": "道場內（待確認樓層）",
        "description": "會議與小組共修場地（初始建置資料，容納人數與樓層位置可依實際狀況調整）。",
    },
    {
        "name": "知足室",
        "capacity": 30,
        "location": "道場內（待確認樓層）",
        "description": "會議與小組共修場地（初始建置資料，容納人數與樓層位置可依實際狀況調整）。",
    },
    {
        "name": "藝文中心",
        "capacity": 50,
        "location": "道場內（待確認樓層）",
        "description": "藝文展覽與人文課程場地（初始建置資料，容納人數與樓層位置可依實際狀況調整）。",
    },
    {
        "name": "中庭廣場",
        "capacity": 100,
        "location": "道場中庭",
        "description": "開放式大型活動與集會場地（初始建置資料，容納人數與位置可依實際狀況調整）。",
    },
    {
        "name": "和氣室",
        "capacity": 30,
        "location": "道場內（待確認樓層）",
        "description": "會議與小組共修場地（初始建置資料，容納人數與樓層位置可依實際狀況調整）。",
    },
    {
        "name": "慈誠護法室",
        "capacity": 30,
        "location": "道場內（待確認樓層）",
        "description": "慈誠護法會議與活動場地（初始建置資料，容納人數與樓層位置可依實際狀況調整）。",
    },
    {
        "name": "文宣室",
        "capacity": 20,
        "location": "道場內（待確認樓層）",
        "description": "文宣企劃與會議空間（初始建置資料，容納人數與樓層位置可依實際狀況調整）。",
    },
    {
        "name": "電腦教室",
        "capacity": 30,
        "location": "道場內（待確認樓層）",
        "description": "電腦教學與資訊研習場地（初始建置資料，容納人數與樓層位置可依實際狀況調整）。",
    },
    {
        "name": "環保站",
        "capacity": 40,
        "location": "環保站",
        "description": "資源回收與環保實作活動場地（初始建置資料，容納人數與位置可依實際狀況調整）。",
    },
    {
        "name": "社區公園",
        "capacity": 50,
        "location": "社區公園（活動登記者請於備註註明活動的地方）",
        "description": "社區戶外活動場地；登記活動或借用時請務必於備註註明實際公園名稱與活動地點。",
    },
    {
        "name": "其他場地",
        "capacity": 30,
        "location": "其他場地（活動登記者請於備註註明活動的地方）",
        "description": "其他未列於清單之彈性場地；登記活動或借用時請務必於備註註明實際活動地點。",
    },
]


class Command(BaseCommand):
    help = "建立道場初始場地列表（若場地名稱已存在則略過，可重複執行）"

    def handle(self, *args, **options):
        created_count = 0
        skipped_count = 0

        for item in INITIAL_VENUES:
            venue, created = Venue.objects.get_or_create(
                name=item["name"],
                defaults={
                    "capacity": item["capacity"],
                    "location": item["location"],
                    "description": item["description"],
                    "is_active": True,
                },
            )
            if created:
                created_count += 1
                self.stdout.write(self.style.SUCCESS(f"已建立場地：{venue.name} (ID: {venue.id})"))
            else:
                skipped_count += 1
                self.stdout.write(f"場地已存在，略過：{venue.name} (ID: {venue.id})")

        self.stdout.write(
            self.style.SUCCESS(
                f"完成！本次新增 {created_count} 個場地，略過 {skipped_count} 個已存在場地。"
            )
        )
