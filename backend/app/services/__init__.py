"""Services: the parts of AllergyMap that hold no Flask and no MongoDB code.

Modules here take plain values and documents and return plain results, so
every claim the thesis makes about them can be tested directly, without a
database or a running application.

* `correlation`, `statistics` and `map_snapshot` analyse environmental data.
* `timeseries` turns the hourly record into daily features, and `risk` scores
  a day for one participant's allergy profile.
* `otp` and `sessions` build the account records that the routes store.
* `mailer` renders and sends email; sending is its only side effect.
"""
